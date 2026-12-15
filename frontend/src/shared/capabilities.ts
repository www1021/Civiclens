// 界面能力清单：「谁看得到什么」的唯一真源。
//
// 为什么单独抽一层：改之前，角色判定散在 MainScreen / JobHistory /
// ReviewScheduling 等组件里共十余处 `role === "admin" || role === "reviewer"`。
// 想收起业务端的两个只读页，得逐个改、还容易漏；管理员端也跟着被牵动。
// 现在按角色声明能力，组件只消费结果，改一处即可。
//
// 边界（重要）：这不是权限层，也不替代权限层。后端已逐路由强制
// `require_role` / `_require_label_reviewer` / `_require_job_access`，统计口径与
// 调度队列正文也由服务端按角色收窄。这里只决定界面呈现，隐藏入口
// 不等于拒绝访问；反过来，界面可见也不等于有权限。
//
// 取舍（2026-11-13，方案 A）：没有拆成两个 URL 入口或两套工程（方案 B/C）。
// 同域共享同一个 token，业务人员手敲管理端地址仍要靠服务端 role 守卫，
// 拆壳不增加任何权限，只多出路由、SPA fallback 和两份导航维护成本。
// 将来若要独立部署，两个壳可以直接复用这份清单，不需要返工。

import type { TabKey } from "./types";

export type Role = "admin" | "reviewer" | "operator";

export type Capabilities = {
  /** 可见的一级入口，数组顺序即导航顺序 */
  tabs: readonly TabKey[];
  /** 顶栏「用户管理」：账号管理、待审申请、登录记录 */
  canManageUsers: boolean;
  /** 任务历史里的「标为已复核 / 标为已归档」 */
  canReviewJobs: boolean;
  /** 统计看全库、调度队列可看正文片段（真实隔离在后端，这里只驱动文案） */
  platformWideStats: boolean;
};

const ALL_TABS: readonly TabKey[] = [
  "workbench", "history", "schedule", "assistant", "labels", "model",
];

// 业务人员只留日常要用的三件事：上传分类、看自己的任务历史、带引用的问答。
// 收起「复核调度」：队列来自 configs/gd_city_governance_demo.json 的演示数据集，
// 不是他上传的材料，看起来像待办却点不动，比空白更容易误导。
// 收起「模型说明」：分词器、轮廓系数、部门规则关键词是开发与答辩视角，
// 业务人员要的是「我这一份为什么归到这一类」，不该独立成一页。
const OPERATOR_TABS: readonly TabKey[] = ["workbench", "history", "assistant"];

export const CAPABILITIES: Readonly<Record<Role, Capabilities>> = {
  // 管理员与复核员保持改动前的完整界面，管理员端零变化。
  admin: {
    tabs: ALL_TABS,
    canManageUsers: true,
    canReviewJobs: true,
    platformWideStats: true,
  },
  reviewer: {
    tabs: ALL_TABS,
    canManageUsers: false,
    canReviewJobs: true,
    platformWideStats: true,
  },
  operator: {
    tabs: OPERATOR_TABS,
    canManageUsers: false,
    canReviewJobs: false,
    platformWideStats: false,
  },
};

/** 未知角色一律按最小权限处理，避免后端将来新增角色时误开放界面。 */
export function capabilitiesFor(role: string): Capabilities {
  switch (role) {
    case "admin":
      return CAPABILITIES.admin;
    case "reviewer":
      return CAPABILITIES.reviewer;
    default:
      return CAPABILITIES.operator;
  }
}
