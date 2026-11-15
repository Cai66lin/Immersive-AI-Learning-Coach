from app.db.engine import get_db
from app.db.models.models import Model
from app.db.models.providers import Provider
from bilinote_runtime.profile import is_desktop
from bilinote_runtime.model_registry import ModelRegistry


def get_model_by_provider_and_name(provider_id: int, model_name: str):
    if is_desktop():
        return next((row for row in ModelRegistry().models(provider_id, enabled_only=False)
                     if row['model_name'] == model_name), None)
    db = next(get_db())
    try:
        model = db.query(Model).filter_by(provider_id=provider_id, model_name=model_name).first()
        if model:
            return {
                "id": model.id,
                "provider_id": model.provider_id,
                "model_name": model.model_name,
                "created_at": model.created_at,
            }
        return None
    finally:
        db.close()


def insert_model(provider_id: int, model_name: str):
    if is_desktop():
        return ModelRegistry().save_model(provider_id, model_name)
    db = next(get_db())
    try:
        model = Model(provider_id=provider_id, model_name=model_name)
        db.add(model)
        db.commit()
        db.refresh(model)
        return {
            "id": model.id,
            "provider_id": model.provider_id,
            "model_name": model.model_name,
            "created_at": model.created_at,
        }
    finally:
        db.close()


def get_models_by_provider(provider_id: int):
    if is_desktop():
        return ModelRegistry().models(provider_id, enabled_only=False)
    db = next(get_db())
    try:
        models = db.query(Model).filter_by(provider_id=provider_id).all()
        return [{"id": m.id, "model_name": m.model_name} for m in models]
    finally:
        db.close()


def delete_model(model_id: int):
    if is_desktop():
        ModelRegistry().delete_model(model_id)
        return
    db = next(get_db())
    try:
        model = db.query(Model).filter_by(id=model_id).first()
        if model:
            db.delete(model)
            db.commit()
    finally:
        db.close()


def get_all_models():
    if is_desktop():
        return ModelRegistry().models()
    db = next(get_db())
    try:
        # 只查询启用状态供应商的模型
        models = db.query(Model).join(Provider, Model.provider_id == Provider.id).filter(Provider.enabled == 1).all()
        return [
            {"id": m.id, "provider_id": m.provider_id, "model_name": m.model_name}
            for m in models
        ]
    finally:
        db.close()
