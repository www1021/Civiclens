import React from "react";
import { AlertTriangle, Cpu, Loader2, RotateCw } from "lucide-react";
import { AuthError, apiFetch } from "../../api/client";
import { Metric } from "../../shared/ui";
import type { DepartmentRules, ModelSummary } from "../../shared/types";

/** 诊断指标的展示元信息：中文名 + 判读方向。键名来自 text_model.py 的 metrics。 */
const DIAGNOSTIC_META: Record<string, { label: string; hint: string }> = {
  sample_count: { label: "训练样本数", hint: "参与聚类的文档数" },
  feature_count: { label: "特征维度", hint: "TF-IDF 词表规模" },
  cluster_count: { label: "聚类数", hint: "实际划分的主题数" },
  svd_components_used: { label: "SVD 维度", hint: "降维后保留的维度，0 表示未降维" },
  silhouette: { label: "轮廓系数", hint: "越接近 1 越分得开，负值表示重叠严重" },
  calinski_harabasz: { label: "CH 指数", hint: "越大越好，簇间越分散簇内越紧凑" },
  davies_bouldin: { label: "DB 指数", hint: "越小越好，接近 0 表示簇间界限清晰" },
};

function diagnosticValue(value: unknown): string {
  if (typeof value === "number") return Number.isInteger(value) ? String(value) : value.toFixed(4);
  if (typeof value === "boolean") return value ? "是" : "否";
  if (value === null || value === undefined || value === "") return "-";
  if (typeof value === "object") return "（复杂值）";
  return String(value);
}

export function ModelInfo({ token, onAuthError }: {
  token: string;
  onAuthError: () => void;
}) {
  const [summary, setSummary] = React.useState<ModelSummary | null>(null);
  const [rules, setRules] = React.useState<DepartmentRules | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState("");
  const [reloadKey, setReloadKey] = React.useState(0);

  React.useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    Promise.all([
      apiFetch<ModelSummary>("/api/model/summary", token),
      apiFetch<DepartmentRules>("/api/departments/rules", token),
    ])
      .then(([summaryData, rulesData]) => {
        if (cancelled) return;
        setSummary(summaryData);
        setRules(rulesData);
      })
      .catch((err) => {
        if (cancelled) return;
        if (err instanceof AuthError) onAuthError();
        else setError(err instanceof Error ? err.message : "加载模型说明失败");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [token, reloadKey, onAuthError]);

  if (loading) {
    return (
      <section className="workspace history-panel">
        <div className="result-panel">
          <div className="schedule-loading">
            <Loader2 className="spin" size={22} />
            <span>正在读取模型与规则配置…</span>
          </div>
        </div>
      </section>
    );
  }

  if (error || !summary) {
    return (
      <section className="workspace history-panel">
        <div className="result-panel">
          <div className="state-panel" role="alert">
            <AlertTriangle size={18} />
            <div className="state-panel-body">
              <strong>模型说明暂时不可用</strong>
              <p>{error || "未取到模型摘要"}</p>
              <p className="state-panel-hint">模型配置在服务启动时加载，若持续失败请查看后端日志。</p>
            </div>
            <button type="button" className="retry-btn" onClick={() => setReloadKey((key) => key + 1)}>
              <RotateCw size={14} /> 重新加载
            </button>
          </div>
        </div>
      </section>
    );
  }

  const supervised = summary.supervised_classifier;
  const diagnostics = Object.entries(summary.diagnostics ?? {});
  const topics = summary.topics ?? [];
  const departments = rules?.departments ?? [];

  return (
    <section className="workspace history-panel">
      <div className="result-panel">
        <div className="metrics metrics-wide">
          <Metric label="分类后端" value={summary.backend} hint="主题聚类所用后端" />
          <Metric label="分词器" value={summary.tokenizer} hint="中文分词方案" />
          <Metric label="主题数" value={topics.length} hint="可归档的类别数" />
          <Metric
            label="监督分类器"
            value={supervised.ready ? "已就绪" : "未启用"}
            hint={supervised.ready ? `${supervised.label_count} 类 / ${supervised.sample_count} 样本` : (supervised.reason || "回退到规则与聚类")}
          />
          <Metric label="部门规则" value={departments.length} hint="可识别的部门条目" />
        </div>

        <div className="model-note">
          <Cpu size={14} />
          <span>
            本页为只读说明，用于回答「这条材料为什么被归到这个类别」。
            主题由 TF-IDF 向量聚类得到，每个主题用高频词命名；部门按配置的别名与业务关键词匹配。
          </span>
        </div>

        <div className="history-head">
          <div className="section-title">
            <span>主题与判定关键词</span>
            <b>{topics.length} 类</b>
          </div>
        </div>
        <p className="table-scroll-hint">左右滑动查看完整表格</p>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>分类号</th>
                <th>主题名称</th>
                <th>高频判定词（前 12）</th>
              </tr>
            </thead>
            <tbody>
              {topics.length ? topics.map((topic) => (
                <tr key={topic.label}>
                  <td><span className="code">{topic.classification_code || "-"}</span></td>
                  <td><strong>{topic.topic_name || `主题 ${topic.label}`}</strong></td>
                  <td>
                    <div className="term-chips">
                      {topic.top_terms.length
                        ? topic.top_terms.map((term) => <span className="term-chip" key={term}>{term}</span>)
                        : <span className="async-task-meta">该主题无高频词</span>}
                    </div>
                  </td>
                </tr>
              )) : (
                <tr>
                  <td className="empty-table" colSpan={3}>
                    <strong>未加载主题模型</strong>
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>

        <div className="history-head">
          <div className="section-title">
            <span>聚类质量诊断</span>
            <b>{diagnostics.length} 项指标</b>
          </div>
        </div>
        <div className="diagnostic-grid">
          {diagnostics.length ? diagnostics.map(([key, value]) => (
            <div className="diagnostic-item" key={key}>
              <span>{DIAGNOSTIC_META[key]?.label ?? key}</span>
              <b>{diagnosticValue(value)}</b>
              <small>{DIAGNOSTIC_META[key]?.hint ?? "模型训练时记录的指标"}</small>
            </div>
          )) : (
            <p className="async-task-meta">该模型未记录诊断指标。</p>
          )}
        </div>

        <div className="history-head">
          <div className="section-title">
            <span>有监督分类器</span>
            <b>{supervised.ready ? "参与分类" : "未参与"}</b>
          </div>
        </div>
        <div className="supervised-card">
          <dl>
            <dt>状态</dt>
            <dd>
              <span className={`reg-badge${supervised.ready ? " is-ok" : ""}`}>
                {supervised.ready ? "已加载" : "未启用"}
              </span>
              {!supervised.ready && supervised.reason && <small>{supervised.reason}</small>}
            </dd>
            <dt>模型版本</dt>
            <dd>{supervised.version || "-"}</dd>
            <dt>覆盖类别</dt>
            <dd>{supervised.label_count} 类{supervised.labels.length ? `：${supervised.labels.join("、")}` : ""}</dd>
            <dt>训练样本</dt>
            <dd>{supervised.sample_count} 条</dd>
            <dt>灰度版本</dt>
            <dd>
              {supervised.canary_version
                ? `${supervised.canary_version}（分流 ${Math.round((supervised.canary_fraction ?? 0) * 100)}%）`
                : "无灰度分流"}
            </dd>
            {supervised.load_note && (
              <>
                <dt>加载说明</dt>
                <dd>{supervised.load_note}</dd>
              </>
            )}
          </dl>
          <p className="async-task-meta">
            监督分类器在规则与聚类之后作为「高置信覆盖」使用；未就绪时自动跳过，不影响主流程。
          </p>
        </div>

        <div className="history-head">
          <div className="section-title">
            <span>部门识别规则</span>
            <b>{departments.length} 个部门</b>
          </div>
        </div>
        <p className="async-task-meta">
          默认部门：{rules?.default_department || "未设置"}（正文未命中任何部门时归入此项）
        </p>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>部门</th>
                <th>别名数</th>
                <th>下级部门数</th>
                <th>业务关键词数</th>
                <th>关键词预览</th>
              </tr>
            </thead>
            <tbody>
              {departments.length ? departments.map((item) => (
                <tr key={item.name}>
                  <td><strong>{item.name}</strong></td>
                  <td>{item.alias_count}</td>
                  <td>{item.child_count}</td>
                  <td>{item.keyword_count}</td>
                  <td>
                    <div className="term-chips">
                      {item.keywords_preview.length
                        ? item.keywords_preview.map((term) => <span className="term-chip" key={term}>{term}</span>)
                        : <span className="async-task-meta">未配置</span>}
                    </div>
                  </td>
                </tr>
              )) : (
                <tr>
                  <td className="empty-table" colSpan={5}>
                    <strong>未加载部门规则</strong>
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </section>
  );
}
