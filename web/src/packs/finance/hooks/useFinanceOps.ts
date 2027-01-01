/**
 * React Query hooks for the finance-ops panels. Reads are keyed under one
 * `financeOps` root so a successful sync, approval or run can invalidate the
 * whole ops view at once without touching other pages' caches.
 */
import { useQuery } from '@tanstack/react-query';
import {
  errorStatus,
  getAutopilotConfig,
  getAllocationConfig,
  getLedgerOrders,
  getLedgerPositions,
  getLedgerSnapshot,
  getPaperTrial,
  getPrivateAsset,
  getRotationRun,
  getValidationTrial,
  listAssetEvents,
  listAssetVersions,
  listAutopilotOrders,
  listAutopilotRuns,
  listLedgerAccounts,
  listLedgerFindings,
  listPaperTrials,
  listPrivateAssets,
  listRotationRuns,
  listSyncRuns,
  listValidationTrials,
  searchPrivateAssets,
  type AssetListParams,
} from './financeOpsApi';

export const opsKeys = {
  all: ['financeOps'] as const,
  ledger: () => [...opsKeys.all, 'ledger'] as const,
  ledgerAccounts: () => [...opsKeys.ledger(), 'accounts'] as const,
  ledgerSnapshot: (accId: string, trdEnv?: string) => [...opsKeys.ledger(), 'snapshot', accId, trdEnv ?? ''] as const,
  ledgerPositions: (accId: string, trdEnv?: string) => [...opsKeys.ledger(), 'positions', accId, trdEnv ?? ''] as const,
  ledgerOrders: (accId: string, trdEnv?: string) => [...opsKeys.ledger(), 'orders', accId, trdEnv ?? ''] as const,
  syncRuns: () => [...opsKeys.ledger(), 'sync-runs'] as const,
  findings: () => [...opsKeys.ledger(), 'findings'] as const,
  autopilot: () => [...opsKeys.all, 'autopilot'] as const,
  autopilotConfig: () => [...opsKeys.autopilot(), 'config'] as const,
  autopilotRuns: () => [...opsKeys.autopilot(), 'runs'] as const,
  autopilotOrders: (state?: string) => [...opsKeys.autopilot(), 'orders', state ?? 'all'] as const,
  rotation: () => [...opsKeys.all, 'rotation'] as const,
  rotationRuns: () => [...opsKeys.rotation(), 'runs'] as const,
  rotationRun: (runId: string) => [...opsKeys.rotation(), 'run', runId] as const,
  allocationConfig: () => [...opsKeys.all, 'allocation', 'config'] as const,
  validation: () => [...opsKeys.all, 'validation'] as const,
  validationTrials: () => [...opsKeys.validation(), 'trials'] as const,
  validationTrial: (trialId: string) => [...opsKeys.validation(), 'trial', trialId] as const,
  paper: () => [...opsKeys.all, 'paper'] as const,
  paperTrials: () => [...opsKeys.paper(), 'trials'] as const,
  paperTrial: (trialId: string) => [...opsKeys.paper(), 'trial', trialId] as const,
  assets: () => [...opsKeys.all, 'assets'] as const,
  assetList: (params: AssetListParams & { q?: string }) =>
    [...opsKeys.assets(), 'list', params.status, params.kinds ?? [], params.scope ?? {}, params.q ?? '', params.limit ?? 100, params.offset ?? 0] as const,
  asset: (assetId: string) => [...opsKeys.assets(), 'detail', assetId] as const,
  assetVersions: (assetId: string) => [...opsKeys.assets(), 'versions', assetId] as const,
  assetEvents: (assetId: string) => [...opsKeys.assets(), 'events', assetId] as const,
};

/** Do not retry a refusal the server will keep giving (4xx); one retry for a blip. */
export function opsRetry(failureCount: number, err: unknown): boolean {
  const status = errorStatus(err);
  if (status !== undefined && status >= 400 && status < 500) return false;
  return failureCount < 1;
}

const READ = { retry: opsRetry, staleTime: 10_000 } as const;

export function useLedgerAccounts(enabled = true) {
  return useQuery({ queryKey: opsKeys.ledgerAccounts(), queryFn: listLedgerAccounts, enabled, ...READ });
}

export function useLedgerSnapshot(accId: string | null, trdEnv?: string, enabled = true) {
  return useQuery({
    queryKey: opsKeys.ledgerSnapshot(accId ?? '', trdEnv),
    queryFn: () => getLedgerSnapshot(accId as string, trdEnv),
    enabled: enabled && !!accId,
    ...READ,
  });
}

export function useLedgerPositions(accId: string | null, trdEnv?: string, enabled = true) {
  return useQuery({
    queryKey: opsKeys.ledgerPositions(accId ?? '', trdEnv),
    queryFn: () => getLedgerPositions(accId as string, trdEnv),
    enabled: enabled && !!accId,
    ...READ,
  });
}

export function useLedgerOrders(accId: string | null, trdEnv?: string, enabled = true) {
  return useQuery({
    queryKey: opsKeys.ledgerOrders(accId ?? '', trdEnv),
    queryFn: () => getLedgerOrders(accId as string, trdEnv),
    enabled: enabled && !!accId,
    ...READ,
  });
}

export function useSyncRuns(enabled = true) {
  return useQuery({ queryKey: opsKeys.syncRuns(), queryFn: () => listSyncRuns(20), enabled, ...READ });
}

export function useLedgerFindings(enabled = true) {
  return useQuery({ queryKey: opsKeys.findings(), queryFn: () => listLedgerFindings(100), enabled, ...READ });
}

export function useAutopilotConfig(enabled = true) {
  return useQuery({ queryKey: opsKeys.autopilotConfig(), queryFn: getAutopilotConfig, enabled, ...READ });
}

export function useAutopilotRuns(enabled = true) {
  return useQuery({ queryKey: opsKeys.autopilotRuns(), queryFn: () => listAutopilotRuns(100), enabled, ...READ });
}

export function useAutopilotOrders(state?: string, enabled = true) {
  return useQuery({
    queryKey: opsKeys.autopilotOrders(state),
    queryFn: () => listAutopilotOrders(state, 100),
    enabled,
    ...READ,
    staleTime: 5_000,
  });
}

export function useRotationRuns(enabled = true) {
  return useQuery({ queryKey: opsKeys.rotationRuns(), queryFn: () => listRotationRuns(100), enabled, ...READ });
}

export function useRotationRun(runId: string | null, enabled = true) {
  return useQuery({
    queryKey: opsKeys.rotationRun(runId ?? ''),
    queryFn: () => getRotationRun(runId as string),
    enabled: enabled && !!runId,
    ...READ,
  });
}

export function useAllocationConfig(enabled = true) {
  return useQuery({ queryKey: opsKeys.allocationConfig(), queryFn: getAllocationConfig, enabled, ...READ });
}

export function useValidationTrials(enabled = true) {
  return useQuery({ queryKey: opsKeys.validationTrials(), queryFn: () => listValidationTrials(100), enabled, ...READ });
}

export function useValidationTrial(trialId: string | null, enabled = true) {
  return useQuery({
    queryKey: opsKeys.validationTrial(trialId ?? ''),
    queryFn: () => getValidationTrial(trialId as string),
    enabled: enabled && !!trialId,
    ...READ,
  });
}

export function usePaperTrials(enabled = true) {
  return useQuery({ queryKey: opsKeys.paperTrials(), queryFn: () => listPaperTrials(100), enabled, ...READ });
}

export function usePaperTrial(trialId: string | null, enabled = true) {
  return useQuery({
    queryKey: opsKeys.paperTrial(trialId ?? ''),
    queryFn: () => getPaperTrial(trialId as string),
    enabled: enabled && !!trialId,
    ...READ,
  });
}

export function usePrivateAssets(params: AssetListParams & { q?: string }, enabled = true) {
  return useQuery({
    queryKey: opsKeys.assetList(params),
    queryFn: () => (params.q ? searchPrivateAssets({ ...params, q: params.q }) : listPrivateAssets(params)),
    enabled,
    ...READ,
  });
}

export function usePrivateAsset(assetId: string | null, enabled = true) {
  return useQuery({
    queryKey: opsKeys.asset(assetId ?? ''),
    queryFn: () => getPrivateAsset(assetId as string, true),
    enabled: enabled && !!assetId,
    ...READ,
  });
}

export function useAssetVersions(assetId: string | null, enabled = true) {
  return useQuery({
    queryKey: opsKeys.assetVersions(assetId ?? ''),
    queryFn: () => listAssetVersions(assetId as string),
    enabled: enabled && !!assetId,
    ...READ,
  });
}

export function useAssetEvents(assetId: string | null, enabled = true) {
  return useQuery({
    queryKey: opsKeys.assetEvents(assetId ?? ''),
    queryFn: () => listAssetEvents(assetId as string),
    enabled: enabled && !!assetId,
    ...READ,
  });
}
