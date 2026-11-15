import { useSyncExternalStore } from 'react'
import { getPersistenceStatus, subscribePersistenceStatus } from '@/store/persistenceStatus'

export const usePersistenceStatus = () => useSyncExternalStore(
  subscribePersistenceStatus, getPersistenceStatus, getPersistenceStatus
)
