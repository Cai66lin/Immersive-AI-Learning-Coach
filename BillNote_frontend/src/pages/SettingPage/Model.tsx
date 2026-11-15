import Provider from '@/components/Form/modelForm/Provider.tsx'
import { Outlet } from 'react-router-dom'
import { isDesktopWorkspace } from '@/utils/apiBase'
import LearningModelRoutes from './LearningModelRoutes'
import ModelRuntimeSettings from './ModelRuntimeSettings'

const Model = () => {
  return (
    <div className={'flex h-full min-h-0 bg-white'}>
      <div className={'min-h-0 flex-1/5 overflow-y-auto border-r border-neutral-200 p-2'}>
        <Provider></Provider>
      </div>
      <div className={'min-h-0 flex-4/5 overflow-y-auto'}>
        {isDesktopWorkspace && <LearningModelRoutes />}
        {isDesktopWorkspace && <ModelRuntimeSettings />}
        <Outlet />
      </div>
    </div>
  )
}
export default Model
