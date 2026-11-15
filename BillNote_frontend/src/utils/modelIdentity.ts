export interface ModelIdentity { id: string | number; provider_id: string; model_name: string }

/** 同名模型必须包含供应商身份；不以展示名猜测实际凭据。 */
export const modelIdentity = (model: Pick<ModelIdentity, 'provider_id' | 'model_name'>) =>
  JSON.stringify([String(model.provider_id), model.model_name])

export function resolveModel<T extends ModelIdentity>(models: T[], reference: string, provider?: string) {
  const exact = models.find(model => modelIdentity(model) === reference)
  if (exact) return exact
  const matches = models.filter(model => model.model_name === reference && (!provider || String(model.provider_id) === String(provider)))
  return matches.length === 1 ? matches[0] : undefined
}
