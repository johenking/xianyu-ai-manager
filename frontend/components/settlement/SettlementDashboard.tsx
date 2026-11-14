import React, { useEffect, useMemo, useState } from 'react';
import { BadgeCheck, CircleDollarSign, Clock3, RefreshCw, Wallet } from 'lucide-react';
import type { SettlementBootstrapResponse, SettlementMonthlyWorkspaceResponse } from '../../types';
import {
  dashboardMoney, dashboardOverview, loadHistoricalDebt, loadRevenueHistory, revenueComparison,
  type DashboardEdits, type RevenuePoint,
} from './settlementDashboardModel';
import './SettlementDashboard.css';

type Props = {
  workspace: SettlementMonthlyWorkspaceResponse;
  bootstrap: SettlementBootstrapResponse | null;
  edits: DashboardEdits;
  userId: number | null;
  loading: boolean;
  reviewAction?: React.ReactNode;
};
type HistoryState = { source: SettlementMonthlyWorkspaceResponse; userId: number | null; points: RevenuePoint[]; pending: boolean };
type DebtState = { source: SettlementMonthlyWorkspaceResponse; userId: number | null; amount: number | null; pending: boolean; error: string };
const SettlementDashboard: React.FC<Props> = ({ workspace, bootstrap, edits, userId, loading, reviewAction }) => {
  const overview = useMemo(() => dashboardOverview(workspace, bootstrap, edits), [workspace, bootstrap, edits]);
  const [retry, setRetry] = useState(0);
  const [history, setHistory] = useState<HistoryState | null>(null);
  const [debt, setDebt] = useState<DebtState | null>(null);

  useEffect(() => {
    if (loading || userId == null || !bootstrap) return;
    const controller = new AbortController();
    const deadline = window.setTimeout(() => controller.abort(), 18_000);
    let active = true;
    setHistory({ source: workspace, userId, points: [], pending: true });
    setDebt({ source: workspace, userId, amount: null, pending: true, error: '' });
    const historyRequest = loadRevenueHistory(workspace, bootstrap.accounts, controller.signal)
      .then((points) => { if (active) setHistory({ source: workspace, userId, points, pending: false }); })
      .catch(() => { if (active) setHistory({ source: workspace, userId, points: [], pending: false }); });
    const debtRequest = (bootstrap.bill_counts.confirmed === 0 ? Promise.resolve(0) : loadHistoricalDebt(workspace.period.period_start, controller.signal))
      .then((amount) => { if (active) setDebt({ source: workspace, userId, amount, pending: false, error: amount == null ? '历史金额待核对' : '' }); })
      .catch(() => { if (active) setDebt({ source: workspace, userId, amount: null, pending: false, error: '历史读取未完成，请刷新统计或查看历史账单' }); });
    void Promise.allSettled([historyRequest, debtRequest]).then(() => window.clearTimeout(deadline));
    return () => { active = false; window.clearTimeout(deadline); controller.abort(); };
  }, [workspace, bootstrap, userId, loading, retry]);

  // Never display an old period's/history user's result even for the frame before effect cleanup.
  const currentHistory = history?.source === workspace && history.userId === userId && !loading ? history : null;
  const currentDebt = debt?.source === workspace && debt.userId === userId && !loading ? debt : null;
  const historical = currentHistory?.points || [];
  const comparison = revenueComparison(overview.revenue, historical.at(-1), workspace.period.is_finished);
  const historicalPending = userId != null && bootstrap != null && (!currentHistory || currentHistory.pending);
  const historyFailed = historical.some((p) => /失败|取消/.test(p.reason));
  const debtLabel = loading || (userId != null && (!currentDebt || currentDebt.pending)) ? '读取中…' : currentDebt?.error ? '暂不可用' : dashboardMoney(currentDebt?.amount);
  const amount = (value: number | null) => loading ? '更新中…' : dashboardMoney(value);
  const metrics = [
    { key: 'revenue', title: '本期总营收', value: amount(overview.revenue.cents), icon: CircleDollarSign, tone: 'gold',
      hint: overview.revenue.cents == null ? overview.revenue.reason : comparison.text, hintTone: comparison.tone,
      description: '本期已开始合作的当前账号营收合计；缺失金额不当作零，不重复扣退款。' },
    { key: 'pending', title: '待结算金额', value: amount(overview.pending), icon: Wallet, tone: 'blue',
      hint: overview.pendingMissing ? `${overview.pendingMissing} 个账号尚待核对` : `${overview.pendingCount} 个账号 · 待确认预览应收`, hintTone: 'neutral',
      description: '未确认账号的服务器预览应收，不是营收或已确认欠款；填写擦亮费并核对后才能得出。' },
    { key: 'confirmed', title: '已确认金额', value: amount(overview.confirmed), icon: BadgeCheck, tone: 'green',
      hint: `本期已收 ${dashboardMoney(overview.received)}`, hintTone: 'neutral',
      description: '本期已确认的我方应收，包含已收和未收；确认账单不等于实际到账。' },
    { key: 'debt', title: '历史欠款', value: debtLabel, icon: Clock3, tone: 'violet',
      hint: currentDebt?.error || '本期之前账单 · 当前未收', hintTone: 'neutral',
      description: '期末早于本期起始日的全部已确认账单当前未收余额，包含已删除或转属账号留下的旧账；不是当时的余额快照。' },
  ];
  return (
    <section className="settlement-dashboard" aria-label="结算可视化概览" aria-busy={loading}>
      <div className="sd-metrics">
        {metrics.map(({ key, title, value, icon: Icon, tone, hint, hintTone, description }) => <article key={key} className="sd-metric" aria-label={title} title={description}>
          <span className={`sd-icon sd-${tone}`}><Icon aria-hidden="true" size={23} /></span>
          <div className="sd-metric-copy"><h3>{title}</h3><strong className="sd-value">{value}</strong><p className={`sd-hint sd-${hintTone}`}>{hint}</p></div>
        </article>)}
      </div>
      {reviewAction && <div className="sd-review-action" aria-label="本期核对操作">{reviewAction}</div>}
      {(historyFailed || currentDebt?.error) && <div className="sd-load-note" role="status"><span>部分历史统计暂未完整读取；结算和编辑仍可正常使用。</span><button type="button" disabled={loading || historicalPending} onClick={() => setRetry((v) => v + 1)}><RefreshCw size={13} aria-hidden="true" />刷新统计</button></div>}
    </section>
  );
};

/** The optional overview must never take the editing workspace down with a statistics failure. */
class DashboardBoundary extends React.Component<Props, { failed: boolean }> {
  // 当前项目未安装 React class 的类型声明；这里只声明运行时由 React 提供的成员，不覆盖实现。
  declare readonly props: Readonly<Props>;
  declare setState: (state: { failed: boolean }) => void;
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  componentDidUpdate(previous: Props) {
    if (this.state.failed && (previous.workspace !== this.props.workspace || previous.userId !== this.props.userId)) this.setState({ failed: false });
  }
  render() {
    return this.state.failed
      ? <section className="settlement-dashboard" aria-label="结算可视化概览"><div className="sd-fallback"><div className="sd-empty" role="status">统计暂不可用，请刷新月结算。下方账号编辑与核对不受影响。</div>{this.props.reviewAction && <div className="sd-review-action" aria-label="本期核对操作">{this.props.reviewAction}</div>}</div></section>
      : <SettlementDashboard {...this.props} />;
  }
}

export default DashboardBoundary;
