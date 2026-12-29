/** Chinese labels and formatting shared by the Aodink workbench pages. */

export function errorText(err: unknown, fallback = '请求失败'): string {
  if (err instanceof Error && err.message) return err.message;
  return fallback;
}

export const ASSET_KINDS: readonly { value: string; label: string }[] = [
  { value: 'principle', label: '原则' },
  { value: 'framework_rule', label: '框架规则' },
  { value: 'framework', label: '框架' },
  { value: 'parameter_threshold', label: '参数阈值' },
  { value: 'parameter', label: '参数' },
  { value: 'strategy_version', label: '策略版本' },
  { value: 'hypothesis', label: '假设' },
  { value: 'review_case', label: '复盘案例' },
  { value: 'review', label: '复盘' },
  { value: 'private_note', label: '私有笔记' },
  { value: 'note', label: '笔记' },
  { value: 'constraint', label: '约束' },
  { value: 'policy', label: '政策' },
];

const KIND_LABELS: Record<string, string> = Object.fromEntries(ASSET_KINDS.map((k) => [k.value, k.label]));

export const kindLabel = (kind: string): string => KIND_LABELS[kind] ?? kind;

export const trdEnvLabel = (env: string | null | undefined): string => {
  if (!env) return '未知';
  const upper = env.toUpperCase();
  if (upper === 'REAL') return '实盘';
  if (upper === 'SIMULATE') return '模拟盘';
  return env;
};

export const trdEnvTone = (env: string | null | undefined): 'warn' | 'info' | 'neutral' => {
  const upper = (env ?? '').toUpperCase();
  if (upper === 'REAL') return 'warn';
  if (upper === 'SIMULATE') return 'info';
  return 'neutral';
};

const TRIAL_STATES: Record<string, string> = {
  draft: '草稿',
  backtesting: '回测中',
  validated: '已验证',
  paper: '模拟盘',
  promoted: '已晋级',
  rejected: '已否决',
  retired: '已退役',
};

export const trialStateLabel = (state: string): string => TRIAL_STATES[state] ?? state;

export const runStatusLabel = (status: string | null | undefined): string => {
  switch (status) {
    case 'completed':
      return '已完成';
    case 'failed':
      return '失败';
    case 'running':
      return '运行中';
    case 'queued':
      return '排队中';
    default:
      return status ?? '未知';
  }
};

const ASSET_STATUSES: Record<string, string> = {
  active: '生效',
  candidate: '候选',
  approved: '已通过',
  rejected: '已驳回',
  superseded: '已取代',
  expired: '已过期',
};

export const assetStatusLabel = (status: string): string => ASSET_STATUSES[status] ?? status;

export const assetStatusTone = (status: string): 'good' | 'warn' | 'bad' | 'neutral' => {
  if (status === 'active') return 'good';
  if (status === 'candidate') return 'warn';
  if (status === 'rejected' || status === 'expired') return 'bad';
  return 'neutral';
};

export const LAYER_ORDER = ['L0', 'L1', 'L2', 'L3', 'L4'] as const;

const LAYER_NAMES: Record<string, string> = {
  L0: '数据时点',
  L1: '统计显著',
  L2: '过拟合检验',
  L3: '交易成本',
  L4: '模拟盘验证',
};

export const layerLabel = (key: string): string => (LAYER_NAMES[key] ? `${key} ${LAYER_NAMES[key]}` : key);

export const layerStatusLabel = (status: string | undefined, passed?: boolean): string => {
  if (status === 'pass' || (status === undefined && passed)) return '通过';
  if (status === 'insufficient') return '数据不足';
  if (status === 'fail' || passed === false) return '未通过';
  return '未运行';
};

export const layerStatusTone = (status: string | undefined, passed?: boolean): 'good' | 'bad' | 'warn' | 'neutral' => {
  if (status === 'pass' || (status === undefined && passed)) return 'good';
  if (status === 'insufficient') return 'warn';
  if (status === 'fail' || passed === false) return 'bad';
  return 'neutral';
};

const SEVERITY_LABELS: Record<string, string> = {
  info: '提示',
  low: '低',
  medium: '中',
  high: '高',
  critical: '严重',
};

export const severityLabel = (severity: string): string => SEVERITY_LABELS[severity.toLowerCase()] ?? severity;

export const severityTone = (severity: string): 'good' | 'warn' | 'bad' | 'neutral' => {
  const s = severity.toLowerCase();
  if (s === 'critical' || s === 'high') return 'bad';
  if (s === 'medium') return 'warn';
  if (s === 'info' || s === 'low') return 'neutral';
  return 'neutral';
};

export const findingKindLabel = (kind: string): string => {
  const labels: Record<string, string> = {
    position_mismatch: '持仓不一致',
    cash_mismatch: '现金不一致',
    order_mismatch: '订单不一致',
    missing_snapshot: '缺少快照',
    asset_mismatch: '资产不一致',
  };
  return labels[kind] ?? kind;
};

export const formatMoney = (value: number | null | undefined, currency?: string | null): string => {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  const amount = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(value);
  return currency ? `${currency} ${amount}` : amount;
};

export const formatNumber = (value: number | null | undefined, digits = 2): string => {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  return new Intl.NumberFormat('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits }).format(value);
};

export const formatPct = (value: number | null | undefined): string => {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—';
  return `${(value * 100).toFixed(2)}%`;
};

export const formatDateTime = (iso: string | null | undefined): string => {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString('zh-CN', { hour12: false });
};
