// 由 main.tsx 拆分而来：函数体保持原样，仅补齐模块边界。
import React from "react";
import { ArrowRight, ChevronDown, ChevronUp, ClipboardList, Cpu, History, Info, LogOut, ShieldCheck, Sparkles, Tags, UploadCloud, Users } from "lucide-react";
import { AboutDialog } from "./AboutDialog";
import { AssistantPanel } from "../features/assistant/AssistantPanel";
import { UserDialog } from "../features/auth/UserDialog";
import { JobHistory } from "../features/history/JobHistory";
import { ReviewScheduling } from "../features/history/ReviewScheduling";
import { LabelReview } from "../features/labels/LabelReview";
import { ModelInfo } from "../features/model/ModelInfo";
import { Workbench } from "../features/workbench/Workbench";
import { capabilitiesFor } from "../shared/capabilities";
import type { Health, NavGroup, SessionUser, TabKey } from "../shared/types";

// 只记住用户是否收起过首屏，不持久化任何任务数据。
const HERO_KEY = "civiclens.hero.collapsed";

export function MainScreen({ token, user, health, onLogout }: {
  token: string;
  user: SessionUser;
  health: Health | null;
  onLogout: () => void;
}) {
  const [tab, setTab] = React.useState<TabKey>("workbench");
  const [aboutOpen, setAboutOpen] = React.useState(false);
  const [usersOpen, setUsersOpen] = React.useState(false);
  const [heroCollapsed, setHeroCollapsed] = React.useState<boolean>(() => {
    try {
      return localStorage.getItem(HERO_KEY) === "1";
    } catch {
      return false;
    }
  });
  const software = health?.software ?? null;

  // 「谁看得到什么」只在 shared/capabilities.ts 声明，组件不再自己判 role。
  const caps = capabilitiesFor(user.role);
  const visibleTabs = new Set<TabKey>(caps.tabs);
  // 隐藏入口的同时也隐藏内容：换账号或旧 tab state 残留时，不会渲染无权页面。
  const activeTab: TabKey = visibleTabs.has(tab) ? tab : caps.tabs[0];
  React.useEffect(() => {
    if (!caps.tabs.includes(tab)) setTab(caps.tabs[0]);
  }, [caps, tab]);

  function setHeroHidden(hidden: boolean) {
    setHeroCollapsed(hidden);
    try {
      localStorage.setItem(HERO_KEY, hidden ? "1" : "0");
    } catch {
      // 隐私模式下 localStorage 不可写：只影响本次会话，不阻断操作。
    }
  }

  // 全量导航定义；按能力清单过滤后再去掉空分组（业务端不会留下空的「系统」组）。
  // 管理员/复核员的清单是全集，过滤结果与改动前逐项一致。
  const allNavGroups: NavGroup[] = [
    {
      label: "工作流",
      items: [
        { key: "workbench", label: "上传分类", icon: UploadCloud, title: "上传分类", desc: "导入多源材料，自动识别部门、类别与风险" },
        { key: "history", label: "任务历史与复核", icon: History, title: "任务历史与复核", desc: "按任务查看归档结果并流转复核状态" },
        { key: "schedule", label: "复核调度", icon: ClipboardList, title: "复核调度", desc: "按人工工时约束生成复核优先级队列" },
      ],
    },
    {
      label: "智能",
      items: [
        { key: "assistant", label: "AI 助手", icon: Sparkles, title: "AI 助手", desc: "本地模型问答，答案附带原文引用" },
      ],
    },
    {
      label: "管理",
      items: [
        { key: "labels", label: "标签复核", icon: Tags, title: "标签复核", desc: "校对规则建议，沉淀金标准样本" },
      ],
    },
    {
      label: "系统",
      items: [
        { key: "model", label: "模型说明", icon: Cpu, title: "模型说明", desc: "查看分类后端、主题判定词与部门识别规则" },
      ],
    },
  ];
  const navGroups = allNavGroups
    .map((group) => ({ ...group, items: group.items.filter((item) => visibleTabs.has(item.key)) }))
    .filter((group) => group.items.length > 0);
  const navItems = navGroups.flatMap((group) => group.items);
  const current = navItems.find((item) => item.key === activeTab);
  const hasSchedule = visibleTabs.has("schedule");

  return (
    <div className="app-shell" data-tab={activeTab}>
      {/* 顶部胶囊导航：与旧侧栏同为一级入口，点一下直达，不新增页面层级 */}
      <header className="top-nav">
        <div className="top-brand">
          <span className="top-brand-mark"><ShieldCheck size={16} /></span>
          <span className="top-brand-text">
            <strong>{software?.short_name ?? "材料审查与复核平台"}</strong>
            <small>城市治理 · 智能归档</small>
          </span>
        </div>

        <nav className="capsule-nav" aria-label="主导航">
          {navItems.map((item) => {
            const Icon = item.icon;
            return (
              <button
                key={item.key}
                type="button"
                className={`top-nav-item${activeTab === item.key ? " active" : ""}`}
                onClick={() => setTab(item.key)}
                aria-current={activeTab === item.key ? "page" : undefined}
                title={item.desc}
              >
                <Icon size={15} />
                {item.label}
              </button>
            );
          })}
        </nav>

        <div className="top-tools">
          <div className="top-user">
            <span className="top-avatar" aria-hidden="true">{user.username.slice(0, 1)}</span>
            <span className="top-user-meta">
              <strong>{user.username}</strong>
              <small>{user.role_label}</small>
            </span>
          </div>
          <button className="top-icon-btn" type="button" onClick={() => setAboutOpen(true)} title="关于本软件" aria-label="关于本软件">
            <Info size={15} />
          </button>
          {caps.canManageUsers && (
            <button className="top-icon-btn" type="button" onClick={() => setUsersOpen(true)} title="用户管理" aria-label="用户管理">
              <Users size={15} />
            </button>
          )}
          <button className="top-icon-btn" type="button" onClick={onLogout} title="退出登录" aria-label="退出登录">
            <LogOut size={15} />
          </button>
        </div>
      </header>

      <div className="app-main">
        <header className="page-head">
          <div className="page-title">
            <h1>{current?.title}</h1>
            <p>{current?.desc}</p>
          </div>
          <div className="page-actions">
            <span className="status"><ShieldCheck size={14} /> {health ? "模型就绪" : "等待后端"}</span>
            <span className="status mono">{health?.model_backend ?? "unknown"} / {health?.tokenizer ?? "unknown"}</span>
            {software && <span className="status mono">V{software.version}</span>}
          </div>
        </header>

        <div className="page-body" key={activeTab}>
          {/* 大图首屏只在默认工作台出现，收起状态本地记住；不占其它页面的纵向空间 */}
          {activeTab === "workbench" && (heroCollapsed ? (
            <div className="hero-collapsed">
              <span className="hero-collapsed-title">城市治理材料智能审查平台</span>
              <button className="hero-mini" type="button" onClick={() => setHeroHidden(false)}>
                <ChevronDown size={14} /> 展开首屏
              </button>
            </div>
          ) : (
            <section className="workbench-hero" aria-label="平台概览">
              <div className="hero-art" aria-hidden="true" />
              <div className="hero-content">
                <div className="hero-copy">
                  <span className="hero-kicker">城市治理 · 智能归档</span>
                  <h2>城市治理材料智能审查平台</h2>
                  <p>多源材料归档 · 风险识别 · 人工复核 · 带证据的问答</p>
                  <div className="hero-actions">
                    {/* 首屏按钮保持「真实可点的入口」：无调度权限时不渲染该入口，
                        剩下的任务历史升为主按钮，不放跳不到页面的假按钮。 */}
                    {hasSchedule && (
                      <button className="hero-btn primary" type="button" onClick={() => setTab("schedule")}>
                        前往复核调度 <ArrowRight size={14} />
                      </button>
                    )}
                    <button className={`hero-btn ${hasSchedule ? "ghost" : "primary"}`} type="button" onClick={() => setTab("history")}>
                      查看任务历史
                    </button>
                  </div>
                </div>
                <div className="hero-status">
                  <span className="hero-status-title">当前运行环境</span>
                  <span className="hero-status-line">
                    <i className={health ? "ok" : "off"} aria-hidden="true" />
                    {health ? "模型就绪" : "等待后端"}
                  </span>
                  <span className="hero-status-line mono">
                    {health?.model_backend ?? "unknown"} / {health?.tokenizer ?? "unknown"}
                  </span>
                  {software && <span className="hero-status-line mono">V{software.version}</span>}
                </div>
              </div>
              <button className="hero-mini hero-collapse" type="button" onClick={() => setHeroHidden(true)}>
                <ChevronUp size={14} /> 收起首屏
              </button>
            </section>
          ))}

          {activeTab === "workbench" && <Workbench token={token} onAuthError={onLogout} />}
          {activeTab === "history" && <JobHistory token={token} user={user} canReview={caps.canReviewJobs} onAuthError={onLogout} />}
          {activeTab === "schedule" && <ReviewScheduling token={token} platformWideStats={caps.platformWideStats} onAuthError={onLogout} />}
          {activeTab === "assistant" && (
            <AssistantPanel
              token={token}
              onAuthError={onLogout}
              health={health}
              onGoWorkbench={() => setTab("workbench")}
            />
          )}
          {activeTab === "labels" && <LabelReview token={token} onAuthError={onLogout} />}
          {activeTab === "model" && <ModelInfo token={token} onAuthError={onLogout} />}
        </div>
      </div>

      {aboutOpen && <AboutDialog software={software} health={health} onClose={() => setAboutOpen(false)} />}
      {usersOpen && caps.canManageUsers && (
        <UserDialog
          token={token}
          currentUsername={user.username}
          onAuthError={onLogout}
          onClose={() => setUsersOpen(false)}
        />
      )}
    </div>
  );
}
