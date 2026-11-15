import { defineConfig, type Plugin, type UserConfig } from 'vite'
import { fileURLToPath } from 'node:url'
import productionConfig from '../vite.config'
import { loadProductionReplay, routeProductionReplay } from './helpers/productionReplay.mjs'

/** 仅显式指定此测试配置才装载私有副本；正式配置和入口均不修改。 */
export default defineConfig(async (environment): Promise<UserConfig> => {
  if (environment.command !== 'serve') throw new Error('生产副本测试配置禁止构建安装版资源')
  const base =
    typeof productionConfig === 'function' ? await productionConfig(environment) : productionConfig
  const dataset = loadProductionReplay()
  const replay: Plugin = {
    name: 'local-frozen-history-only',
    configureServer(server) {
      server.middlewares.use(async (req, res, next) => {
        const pathname = (req.url || '').split('?')[0]
        if (!/^\/(?:__startup|api|static)(?:\/|$)/.test(pathname)) return next()
        res.setHeader('Cache-Control', 'no-store')
        res.setHeader('Content-Type', 'application/json; charset=utf-8')
        try {
          if (
            req.headers.host !== '127.0.0.1:3016' ||
            (req.headers.origin && req.headers.origin !== 'http://127.0.0.1:3016') ||
            req.headers['sec-fetch-site'] === 'cross-site'
          )
            throw new Error('来源不匹配')
          const chunks: Buffer[] = []
          let length = 0
          for await (const chunk of req) {
            length += chunk.length
            if (length > 64 * 1024 * 1024) throw new Error('请求体超出测试边界')
            chunks.push(Buffer.from(chunk))
          }
          const body = length ? JSON.parse(Buffer.concat(chunks).toString('utf8')) : undefined
          const result = routeProductionReplay(dataset, req.method, pathname, body)
          res.end(JSON.stringify(result))
        } catch {
          res.statusCode = 403
          res.end(
            JSON.stringify({ code: 403, msg: '仅允许已定义的冻结副本读取与核验', data: null })
          )
        }
      })
    },
  }
  return {
    ...base,
    envDir: false,
    define: {
      ...base.define,
      'import.meta.env.VITE_API_BASE_URL': JSON.stringify('/__startup/api'),
      'import.meta.env.VITE_PLATFORM': JSON.stringify('web'),
    },
    plugins: [...(base.plugins ?? []), replay],
    server: {
      ...base.server,
      host: '127.0.0.1',
      port: 3016,
      strictPort: true,
      allowedHosts: ['127.0.0.1'],
      proxy: undefined,
      cors: false,
      fs: { allow: [fileURLToPath(new URL('..', import.meta.url))] },
    },
  }
})
