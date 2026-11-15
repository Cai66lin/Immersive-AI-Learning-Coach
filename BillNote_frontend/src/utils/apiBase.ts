/** 项目与生产显式分流；生产默认值不被项目构建覆盖。 */
export const isProjectDesktop = import.meta.env.VITE_BILINOTE_PROFILE === 'development'
const desktopProfile = import.meta.env.VITE_BILINOTE_DESKTOP
if (desktopProfile !== undefined && desktopProfile !== 'production') throw new Error('桌面构建配置无效')
if (isProjectDesktop && desktopProfile === 'production') throw new Error('桌面构建身份冲突')
export const isDesktopWorkspace = isProjectDesktop || desktopProfile === 'production'
export const apiBase = isProjectDesktop
  ? 'http://127.0.0.1:8484/api'
  : isDesktopWorkspace ? 'http://127.0.0.1:8483/api' : import.meta.env.VITE_API_BASE_URL || '/api'
export const apiUrl = (path: string) => `${apiBase.replace(/\/$/, '')}/${path.replace(/^\//, '')}`
