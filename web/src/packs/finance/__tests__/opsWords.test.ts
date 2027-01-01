import { describe, expect, it } from 'vitest';
import type { TFunction } from 'i18next';
import i18n from '@/i18n';
import {
  ACCOUNT_TAG_KEYS,
  ASSET_EVENT_KEYS,
  ASSET_KIND_KEYS,
  ENV_KEYS,
  LEDGER_ORDER_STATUS_KEYS,
  ORDER_TYPE_KEYS,
  TRIGGER_KEYS,
  VERSION_STATUS_KEYS,
  envModeLabel,
  isSimulate,
  labelOf,
  scopeLabels,
} from '../components/ops/labels';
import { describeGap, describeLayerGaps, describeRunGaps } from '../components/ops/validationReasons';
import { isReadOnlyAutopilotConfig, summarizeAssetTitle } from '../components/ops/assetWords';
import { describeRotationReason } from '../components/ops/rotationWords';
import { describeRiskNote } from '../components/ops/autopilotWords';

const tzh = i18n.getFixedT('zh-CN') as TFunction;
const ten = i18n.getFixedT('en-US') as TFunction;

describe('validation failure reasons in plain language', () => {
  it('reads as Chinese cause plus measured vs threshold, from the structured gaps', () => {
    const line = describeGap('L2', 'pbo', { actual: 0.8, threshold: 0.5 }, tzh);
    expect(line).toContain('过拟合概率');
    expect(line).toContain('实测 0.8 vs 门槛 0.5');
    expect(line).not.toContain('PBO 0.8');
  });

  it('covers prefixed gap keys without leaking the raw key', () => {
    const line = describeGap('L4', 'new_risk_missing:3', { actual: null, threshold: 0 }, tzh);
    expect(line).toContain('第 3 个持仓缺少新增风险');
    expect(line).not.toContain('new_risk_missing');
  });

  it('returns a plain-language fallback when only raw gate reasons exist', () => {
    expect(describeLayerGaps('L1', { passed: false, reasons: ['L1: risk groups 1 < required 30'], gaps: {} }, tzh)).toEqual([
      '未通过，详见原始判定依据',
    ]);
  });

  it('prefixes layer lines for the run-level summary', () => {
    const lines = describeRunGaps(
      {
        L0: { passed: true, reasons: [], gaps: {} },
        L2: { passed: false, reasons: ['L2: pbo'], gaps: { pbo: { actual: 0.8, threshold: 0.5 } } },
        L3: { passed: false, reasons: ['L3: after-cost'], gaps: { after_cost_not_positive: { actual: -20, threshold: 0 } } },
      },
      ['L0', 'L1', 'L2', 'L3', 'L4'],
      tzh,
    );
    expect(lines).toEqual([
      'L2：过拟合概率（PBO）高于门槛（实测 0.8 vs 门槛 0.5）',
      'L3：扣费后净盈亏未大于 0（实测 -20 vs 门槛 0）',
    ]);
  });
});

describe('asset title summaries', () => {
  it('turns a long machine-generated title into symbol + core conclusion', () => {
    const full =
      '活性种子: HK.02145 up 观察 HK.02145：2026-12-14 记录单日涨幅约 4.00%（现价 26.02，前收 25.02），触发 3.0% 异动阈值。当前仅有行情异动观测。';
    const out = summarizeAssetTitle(full);
    expect(out.short).toBe('HK.02145 · 单日涨幅约 4.00%，触发 3.0% 异动阈值');
    expect(out.full).toBe(full);
  });

  it('reads the second seed wording (跌幅 / 超过阈值) the same way', () => {
    const full = '活性种子: HK.02718 down 来源绑定 HK.02718：2026-12-14 记录现价 18.69、前收 19.35、跌幅 3.41%，超过 3.0% 阈值。当前仅确认行情字段。';
    expect(summarizeAssetTitle(full).short).toBe('HK.02718 · 跌幅 3.41%，超过 3.0% 阈值');
  });

  it('keeps a short human title as it is and cuts a long non-symbol one', () => {
    expect(summarizeAssetTitle('风控阈值收紧').short).toBe('风控阈值收紧');
    const long = '这是一条非常长的没有代码前缀也没有行情涨幅描述的人工规则标题，需要在列表中简短显示而不是整段铺开';
    expect(summarizeAssetTitle(long).short.length).toBeLessThanOrEqual(40);
  });
});

describe('rotation action reasons in plain language', () => {
  it('translates server reason templates and keeps an unknown sentence as-is', () => {
    expect(describeRotationReason('rank 2 <= enter_rank 3 and score 0.8123 >= min_score 0.5', tzh)).toBe(
      '排名 2 达到买入线 3，且得分 0.8123 不低于门槛 0.5',
    );
    expect(describeRotationReason('held; rank 2 <= exit_rank 5', tzh)).toBe('持有中：排名 2 未跌破退出线 5');
    expect(describeRotationReason('not held; rank 9 > enter_rank 3', tzh)).toBe('未持有：排名 9 未进入买入线 3');
    expect(describeRotationReason('自定义原因', tzh)).toBe('自定义原因');
  });
});

describe('risk notes in plain language', () => {
  it('translates common risk overlay notes and hides the rest behind a generic line', () => {
    expect(describeRiskNote('risk: HK.00883: no opened_at, max_holding_days skipped', tzh)).toBe(
      '风控：标的 HK.00883 缺少开仓时间，跳过最长持有天数检查',
    );
    expect(describeRiskNote('risk: unconfigured', tzh)).toBe('风控未配置，本轮不做额外限制');
    expect(describeRiskNote('risk: something new', tzh)).toBe('风控提示（展开详情查看原始记录）');
    expect(describeRiskNote('risk: US.PAYX: no opened_at, max_holding_days skipped', ten)).toContain('open time');
  });
});

describe('business labels keep technical codes out of the main UI', () => {
  it('translates scope entries to Chinese and hides technical ids', () => {
    const chips = scopeLabels(
      {
        source: 'aodink',
        source_id: 'f4e6599c-6caa-51a5-a5d6-c0c6863fe433',
        source_table: 'living_seeds',
        symbol: 'HK.02145',
      },
      tzh,
    );
    expect(chips).toEqual(['来源：Aodink', '数据表：观察种子', '标的：HK.02145']);
    expect(chips.join(' ')).not.toMatch(/source_|f4e6599c/);
    expect(scopeLabels({ risk: 'limits' }, tzh)).toEqual(['风控限额']);
  });

  it('translates every label table key in both locales', () => {
    const tables = [ACCOUNT_TAG_KEYS, ASSET_EVENT_KEYS, ASSET_KIND_KEYS, ENV_KEYS, LEDGER_ORDER_STATUS_KEYS, ORDER_TYPE_KEYS, TRIGGER_KEYS, VERSION_STATUS_KEYS];
    for (const table of tables) {
      for (const key of Object.values(table)) {
        expect(tzh(key)).not.toBe(key);
        expect(ten(key)).not.toBe(key);
      }
    }
    expect(labelOf(ENV_KEYS, 'SIMULATE', tzh)).toBe('模拟盘');
    expect(labelOf(ENV_KEYS, 'REAL', tzh)).toBe('实盘 · 只读');
    expect(labelOf({ NORMAL: 'financeOps:labels.orderType.normal' }, 'NORMAL', tzh)).toBe('正常交易');
    expect(labelOf(ACCOUNT_TAG_KEYS, 'STOCK_AND_OPTION', tzh)).toBe('股票与期权');
    expect(labelOf(ACCOUNT_TAG_KEYS, 'STOCK', tzh)).toBe('股票');
    expect(labelOf(ACCOUNT_TAG_KEYS, 'OPTION', tzh)).toBe('期权');
    expect(labelOf(ACCOUNT_TAG_KEYS, 'HKFUND', tzh)).toBe('港股基金');
    expect(labelOf(ACCOUNT_TAG_KEYS, 'USFUND', tzh)).toBe('美股基金');
    expect(labelOf(ACCOUNT_TAG_KEYS, 'HK', tzh)).toBe('HK');
  });

  it('states the identity mode and simulate-only rule', () => {
    expect(envModeLabel('SIMULATE', tzh)).toBe('模拟盘 · 可调度');
    expect(envModeLabel('REAL', tzh)).toBe('实盘 · 只读');
    expect(isSimulate('SIMULATE')).toBe(true);
    expect(isSimulate('REAL')).toBe(false);
    expect(isSimulate(undefined)).toBe(false);
  });
});

describe('REAL autopilot config guard', () => {
  it('treats any non-SIMULATE autopilot config as read-only and allows only SIMULATE', () => {
    expect(isReadOnlyAutopilotConfig({ autopilot: 'config' }, { trd_env: 'REAL' })).toBe(true);
    expect(isReadOnlyAutopilotConfig({ autopilot: 'config' }, {})).toBe(true);
    expect(isReadOnlyAutopilotConfig({ autopilot: 'config' }, { trd_env: 'SIMULATE' })).toBe(false);
    expect(isReadOnlyAutopilotConfig({ risk: 'limits' }, { trd_env: 'REAL' })).toBe(false);
  });
});
