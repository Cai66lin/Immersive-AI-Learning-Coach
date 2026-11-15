"""将本次已验收的生成产物投影为不可变修订，不保留机器临时路径作身份。"""

from copy import deepcopy
from contextlib import closing
from urllib.parse import unquote, urlsplit

from .contracts import RepositoryError, public_metadata


def generated_revision(binding, value):
    if not isinstance(value, dict) or not isinstance(value.get("markdown"), str):
        raise RepositoryError("invalid_revision", 422)
    repository = binding.repository
    run = repository.run(binding.run_id)
    artifacts = {}
    for stage in repository.stages(binding.run_id):
        if stage["stage"] != "postprocess":
            continue
        for item in stage["payload"].get("artifacts", []):
            name = item.get("name")
            if not isinstance(name, str):
                raise RepositoryError("invalid_stage_artifact")
            if name in artifacts and artifacts[name] != item["resource_id"]:
                raise RepositoryError("ambiguous_generated_resource")
            artifacts[name] = item["resource_id"]
    markdown = value["markdown"]
    completion = deepcopy(value.get("completion") or {})
    resources = set()
    for item in completion.get("items", []):
        url = item.get("url")
        if not url:
            # 明确失败的业务项仍保留，不伪造一张已存在的图。
            continue
        parsed = urlsplit(url)
        if parsed.netloc and parsed.hostname not in ("localhost", "127.0.0.1"):
            raise RepositoryError("generated_resource_source_denied")
        if not parsed.path.startswith("/static/screenshots/"):
            raise RepositoryError("generated_resource_source_denied")
        name = unquote(parsed.path).rsplit("/", 1)[-1]
        resource_id = artifacts.get(name)
        if resource_id is None:
            raise RepositoryError("resource_missing")
        replacement = "/api/note-repository/resources/" + resource_id
        markdown = markdown.replace(url, replacement)
        item["url"] = replacement
        item["resource_id"] = resource_id
        resources.add(resource_id)
    if isinstance(completion.get("source"), dict):
        completion["source"].pop("video_path", None)
    audio_meta = public_metadata(deepcopy(value.get("audio_meta") or {}))
    audio_meta.pop("file_path", None)
    audio_meta.pop("video_path", None)
    if isinstance(audio_meta.get("raw_info"), dict):
        audio_meta["raw_info"] = {key: item for key, item in audio_meta["raw_info"].items() if key not in ("path", "file_path", "video_path", "filename", "_filename", "requested_downloads")}
    cover = audio_meta.get("cover_url")
    if isinstance(cover, str) and cover.startswith("/api/note-repository/resources/"):
        resources.add(cover.rsplit("/", 1)[-1])
    from .media import media_inventory
    with closing(repository.database.connect()) as connection:
        media = media_inventory(connection, binding.run_id, run["request"], completion)
    payload = {"markdown": markdown, "transcript": public_metadata(value.get("transcript") or {}), "audio_meta": audio_meta,
               "completion": completion, "form": run["request"],
               "source": {key: run["request"][key] for key in ("video_url", "platform") if key in run["request"]},
               "model": {key: run["request"][key] for key in ("model_name", "provider_id") if key in run["request"]}}
    payload["source"]["media"] = media
    from .resume import current_mapping
    mapping = current_mapping(repository, binding.run_id)
    if mapping is not None:
        actual = mapping['target']['binding']
        payload['form'] = {**run['request'], 'provider_id': actual['provider_id'], 'model_name': actual['model_name']}
        payload['model'] = {'provider_id': actual['provider_id'], 'model_name': actual['model_name'],
                            'revision': mapping['target']['registry_binding']['revision']}
    from .resume import frozen_runtime
    frozen = frozen_runtime(repository, binding.run_id)
    if frozen is not None:
        payload['model']['capabilities'] = {'runtime_profile': frozen['runtime_profile']}
    return payload, sorted(resources)
