<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { apiGet, apiPost, copyToClipboard } from "../api/client";
import { applyState, openSettings, refreshState, toast, useStudioStore } from "../stores/studio";
import FolderPickerModal from "../components/FolderPickerModal.vue";
import DiffPreviewModal from "../components/DiffPreviewModal.vue";
import ConnectivityCheckPanel from "../components/ConnectivityCheckPanel.vue";
import {
  dotColor,
  isTransitionStatus,
  resolveChannels,
  type ServiceCategory,
} from "../utils/channels";
import type {
  ConnectivityCheckResult,
  SafetyMode,
  SnapshotDiffResult,
  SnapshotItem,
} from "../types/studio";

const { store, gatewaysMap, pairCode } = useStudioStore();

const pickerOpen = ref(false);
const activeBottomTab = ref<"tasks" | "history" | "recovery">("tasks");
const selectedCategory = ref<ServiceCategory>("openssh");
const categoryTouched = ref(false);
const checkingTarget = ref("");
const lastCheckedTarget = ref("openssh");
const connResult = ref<ConnectivityCheckResult | null>(null);
const connError = ref("");
const diffModalOpen = ref(false);
const diffLoading = ref(false);
const diffUndoing = ref(false);
const diffData = ref<SnapshotDiffResult | null>(null);
const diffTargetPath = ref("");
const diffFallbackTime = ref("");
const auditQuery = ref("");
const auditOnlyIssues = ref(false);
const auditRefreshing = ref(false);

const SAFETY_TIERS: Array<{ code: SafetyMode; title: string; sub: string }> = [
  { code: "readonly", title: "L1 只读浏览", sub: "仅允许检索与读取，禁改文件禁跑命令" },
  { code: "edit_only", title: "L2 仅改文件", sub: "允许修改工作区文件，禁止运行命令" },
  { code: "full_dev", title: "L3 工作区开发", sub: "工作区内自由读写与执行命令（推荐）" },
  { code: "full_power", title: "L4 全盘开发", sub: "不限目录读写与执行，保留快照保护" },
];

const channels = computed(() => resolveChannels(gatewaysMap.value));

const categoryTabs = computed(() => [
  {
    id: "openssh" as ServiceCategory,
    label: "OpenSSH 穿透",
    showDot: channels.value.openssh.enabled,
    color: dotColor(channels.value.openssh.rawStatus),
  },
  {
    id: "cloudflare" as ServiceCategory,
    label: "Cloudflare 穿透",
    showDot: channels.value.cfAnyEnabled,
    color: channels.value.cfDotColor,
  },
  {
    id: "self_hosted" as ServiceCategory,
    label: "自有服务",
    showDot: channels.value.selfHosted.enabled,
    color: dotColor(channels.value.selfHosted.rawStatus),
  },
]);

watch(
  channels,
  (ch) => {
    if (categoryTouched.value) return;
    if (ch.openssh.rawStatus === "ready") {
      selectedCategory.value = "openssh";
    } else if (ch.cfAnyEnabled) {
      selectedCategory.value = "cloudflare";
    } else if (ch.selfHosted.enabled) {
      selectedCategory.value = "self_hosted";
    }
  },
  { immediate: true },
);

const workspaceEntries = computed(() => {
  const ws = store.state.workspaces || {};
  const rw = ws.roots || [];
  const ro = ws.readonly_roots || ws.readonly_workspace_roots || [];
  const primary = ws.primary || rw[0] || "";
  const seen = new Set<string>();
  const out: Array<{ path: string; access: "readwrite" | "readonly"; isPrimary: boolean }> = [];
  for (const p of rw) {
    if (seen.has(p)) continue;
    seen.add(p);
    out.push({ path: p, access: "readwrite", isPrimary: p === primary });
  }
  for (const p of ro) {
    if (seen.has(p)) continue;
    seen.add(p);
    out.push({ path: p, access: "readonly", isPrimary: false });
  }
  return out;
});

async function copyUrl(url?: string): Promise<void> {
  if (!url) return;
  const ok = await copyToClipboard(url);
  toast(ok ? "已复制 MCP 连接地址" : "复制失败，请手动选择", ok ? "ok" : "error");
}

function selectCategory(cat: ServiceCategory): void {
  categoryTouched.value = true;
  selectedCategory.value = cat;
}

async function checkChannel(targetId: string): Promise<void> {
  checkingTarget.value = targetId;
  lastCheckedTarget.value = targetId;
  connError.value = "";
  try {
    const res = await apiPost<ConnectivityCheckResult>("/api/studio/connectivity-check", {
      gateway_id: targetId,
    });
    if (res.overall_status || res.local_service) {
      connResult.value = res;
      if (res.overall_status === "ok") {
        toast("连通性检查全部畅通", "ok");
      } else if (res.overall_status === "warn") {
        toast("连通性检查完成（存在提醒）", "info");
      } else {
        toast("连通性检查发现异常", "error");
      }
      return;
    }
    connResult.value = null;
    connError.value = res.error || "连通性检查请求失败";
    toast(connError.value, "error");
  } finally {
    checkingTarget.value = "";
  }
}

async function setSafetyMode(mode: SafetyMode): Promise<void> {
  const res = await apiPost("/api/studio/tools-safety", { safety_mode: mode });
  if (!res.ok) {
    toast(res.error || "切换权限档位失败", "error");
    return;
  }
  applyState(res);
  toast(res.message || "已切换安全档位", "ok");
}

async function wsAction(body: Record<string, unknown>, okMsg: string): Promise<void> {
  const res = await apiPost("/api/studio/workspace", body);
  if (!res.ok) {
    toast(res.error || "操作目录失败", "error");
    return;
  }
  applyState(res);
  toast(res.message || okMsg, "ok");
}

async function killTask(jobId?: string): Promise<void> {
  const res = await apiPost(
    "/api/studio/tasks",
    jobId ? { action: "kill", job_id: jobId } : { action: "kill_all" },
  );
  if (!res.ok) {
    toast(res.error || "终止任务失败", "error");
    return;
  }
  applyState(res);
  toast(res.message || "任务已终止", "ok");
}

const auditEvents = computed(() => store.recoveryData.audit_events || []);

const filteredAuditEvents = computed(() => {
  const q = auditQuery.value.trim().toLowerCase();
  return auditEvents.value.filter((ev) => {
    if (auditOnlyIssues.value && ev.ok && !ev.blocked) return false;
    if (!q) return true;
    const hay = [
      ev.title_zh || "",
      ev.tool || "",
      ev.caller || "",
      ev.target_path || "",
      ev.status_label || "",
      ev.error || "",
    ]
      .join(" ")
      .toLowerCase();
    return hay.includes(q);
  });
});

async function refreshAuditHistory(): Promise<void> {
  if (auditRefreshing.value) return;
  auditRefreshing.value = true;
  try {
    await refreshState();
  } finally {
    auditRefreshing.value = false;
  }
}

let diffReqSeq = 0;

async function viewDiff(item: SnapshotItem): Promise<void> {
  const seq = ++diffReqSeq;
  diffTargetPath.value = item.path;
  diffFallbackTime.value = item.latest_at || "";
  diffData.value = null;
  diffModalOpen.value = true;
  diffLoading.value = true;
  try {
    const res = await apiGet<SnapshotDiffResult>(
      `/api/studio/recovery/diff?path=${encodeURIComponent(item.path)}`,
    );
    if (seq !== diffReqSeq) return;
    if (!res.ok) {
      diffModalOpen.value = false;
      toast(res.error || "读取变更差异失败", "error");
      return;
    }
    diffData.value = res;
  } catch {
    if (seq !== diffReqSeq) return;
    diffModalOpen.value = false;
    toast("读取变更差异失败", "error");
  } finally {
    if (seq === diffReqSeq) {
      diffLoading.value = false;
    }
  }
}

function closeDiffModal(): void {
  diffReqSeq += 1;
  diffModalOpen.value = false;
  diffLoading.value = false;
}

async function undoFile(path: string): Promise<void> {
  if (diffUndoing.value) return;
  diffUndoing.value = true;
  try {
    const res = await apiPost("/api/studio/recovery", { action: "undo", path });
    if (!res.ok) {
      toast(res.error || "撤回修改失败", "error");
      return;
    }
    applyState(res);
    if (diffModalOpen.value && (diffTargetPath.value === path || diffData.value?.path === path)) {
      diffModalOpen.value = false;
      diffData.value = null;
    }
    toast(res.message || "已撤回文件修改", "ok");
  } finally {
    diffUndoing.value = false;
  }
}

async function restoreTrash(trashId: string): Promise<void> {
  const res = await apiPost("/api/studio/recovery", {
    action: "restore_trash",
    trash_id: trashId,
  });
  if (!res.ok) {
    toast(res.error || "恢复回收箱文件失败", "error");
    return;
  }
  applyState(res);
  toast(res.message || "已从回收箱恢复", "ok");
}
</script>

<template>
  <div class="stack">
    <!-- Connection Card -->
    <section class="card stack-sm">
      <div class="card-header" style="margin-bottom: 0;">
        <div>
          <h2 class="card-title">远程连接</h2>
          <p class="card-desc">选择当前使用的 HTTPS 连接通道，复制到网页版 Gemini 或 ChatGPT 绑定。</p>
        </div>
        <div class="row">
          <span v-if="pairCode" class="badge badge-accent">
            核对码：<strong class="mono">{{ pairCode }}</strong>
          </span>
          <button type="button" class="btn btn-sm btn-ghost" @click="openSettings('auth')">
            已授权会话：{{ store.state.authorized_sessions_count || 0 }} →
          </button>
          <button type="button" class="btn btn-sm btn-ghost" @click="openSettings('gateways')">
            通道设置 →
          </button>
        </div>
      </div>

      <div class="row">
        <button
          v-for="tab in categoryTabs"
          :key="tab.id"
          type="button"
          class="pill-btn"
          :class="{ active: selectedCategory === tab.id }"
          @click="selectCategory(tab.id)"
        >
          {{ tab.label }}
          <span v-if="tab.showDot" :style="{ color: tab.color }"> ●</span>
        </button>
      </div>

      <!-- OpenSSH Address -->
      <template v-if="selectedCategory === 'openssh'">
        <div v-if="channels.openssh.url" class="url-box">
          <span class="badge" :class="channels.openssh.status.cls">{{ channels.openssh.status.label }}</span>
          <span class="url-text">{{ channels.openssh.url }}</span>
          <button
            type="button"
            class="btn btn-sm"
            :disabled="Boolean(checkingTarget)"
            @click="checkChannel('openssh')"
          >
            {{ checkingTarget === "openssh" ? "检查中…" : "检查连通性" }}
          </button>
          <button type="button" class="btn btn-sm btn-primary" @click="copyUrl(channels.openssh.url)">
            复制地址
          </button>
        </div>
        <div v-else-if="isTransitionStatus(channels.openssh.rawStatus)" class="callout callout-info">
          {{ channels.openssh.progress || "正在启动 OpenSSH 穿透通道…" }}
        </div>
        <div v-else-if="channels.openssh.error" class="callout callout-warn">
          {{ channels.openssh.error }}
        </div>
        <div v-else class="url-box">
          <span class="url-text" style="color: var(--ink-muted);">OpenSSH 穿透当前未开启</span>
          <button type="button" class="btn btn-sm" @click="openSettings('gateways')">去开启 →</button>
        </div>
      </template>

      <!-- Cloudflare Multi-Channel Addresses -->
      <template v-else-if="selectedCategory === 'cloudflare'">
        <template v-if="channels.cfActiveList.length">
          <div
            v-for="cf in channels.cfActiveList"
            :key="cf.id"
            class="stack-sm"
          >
            <div v-if="cf.url" class="url-box">
              <span class="badge">{{ cf.shortLabel }}</span>
              <span class="badge" :class="cf.status.cls">{{ cf.status.label }}</span>
              <span class="url-text">{{ cf.url }}</span>
              <button
                type="button"
                class="btn btn-sm"
                :disabled="Boolean(checkingTarget)"
                @click="checkChannel(cf.id)"
              >
                {{ checkingTarget === cf.id ? "检查中…" : "检查连通性" }}
              </button>
              <button type="button" class="btn btn-sm btn-primary" @click="copyUrl(cf.url)">
                复制地址
              </button>
            </div>
            <div v-else-if="isTransitionStatus(cf.rawStatus)" class="callout callout-info">
              <strong>{{ cf.shortLabel }}：</strong>{{ cf.progress || (cf.rawStatus === "downloading" ? "正在下载 cloudflared 程序…" : "正在启动…") }}
            </div>
            <div v-else-if="cf.error" class="callout callout-warn">
              <strong>{{ cf.shortLabel }}：</strong>{{ cf.error }}
            </div>
            <div v-else class="url-box">
              <span class="badge">{{ cf.shortLabel }}</span>
              <span class="badge" :class="cf.status.cls">{{ cf.status.label }}</span>
              <span class="url-text" style="color: var(--ink-muted);">正在获取公网地址…</span>
            </div>
          </div>
        </template>
        <div v-else class="url-box">
          <span class="url-text" style="color: var(--ink-muted);">尚未开启任何 Cloudflare 穿透方式（临时穿透 / 固定网关 / 域名 Tunnel）</span>
          <button type="button" class="btn btn-sm" @click="openSettings('gateways')">去开启 →</button>
        </div>
      </template>

      <!-- Self-Hosted Direct URL -->
      <template v-else>
        <div v-if="channels.selfHosted.url || channels.selfHosted.configuredUrl" class="url-box">
          <span class="badge" :class="channels.selfHosted.status.cls">{{ channels.selfHosted.status.label }}</span>
          <span class="url-text">{{ channels.selfHosted.url || channels.selfHosted.configuredUrl }}</span>
          <button
            type="button"
            class="btn btn-sm"
            :disabled="Boolean(checkingTarget)"
            @click="checkChannel('self_hosted')"
          >
            {{ checkingTarget === "self_hosted" ? "检查中…" : "检查连通性" }}
          </button>
          <button
            type="button"
            class="btn btn-sm btn-primary"
            @click="copyUrl(channels.selfHosted.url || channels.selfHosted.configuredUrl)"
          >
            复制地址
          </button>
        </div>
        <div v-else class="url-box">
          <span class="url-text" style="color: var(--ink-muted);">尚未填写自有服务外网 HTTPS 地址</span>
          <button type="button" class="btn btn-sm" @click="openSettings('gateways')">去填写 →</button>
        </div>
      </template>

      <ConnectivityCheckPanel
        v-if="connResult"
        :result="connResult"
        :loading="Boolean(checkingTarget)"
        @recheck="checkChannel(lastCheckedTarget)"
        @close="connResult = null"
      />
      <div v-else-if="connError" class="callout callout-danger">{{ connError }}</div>
    </section>

    <!-- Safety Tier Bar -->
    <section class="card stack-sm">
      <div class="card-header" style="margin-bottom: 0;">
        <div>
          <h2 class="card-title">权限档位</h2>
          <p class="card-desc">实时生效，随时可一键切回只读保护。</p>
        </div>
        <button type="button" class="btn btn-sm btn-ghost" @click="openSettings('security')">
          详细安全策略 →
        </button>
      </div>
      <div class="segmented">
        <button
          v-for="tier in SAFETY_TIERS"
          :key="tier.code"
          type="button"
          class="seg-btn"
          :class="{ active: store.state.safety_mode === tier.code }"
          @click="setSafetyMode(tier.code)"
        >
          <div class="seg-title">{{ tier.title }}</div>
          <div class="seg-sub">{{ tier.sub }}</div>
        </button>
      </div>
    </section>

    <!-- Workspaces Card -->
    <section class="card stack-sm">
      <div class="card-header" style="margin-bottom: 0;">
        <div>
          <h2 class="card-title">工作目录</h2>
          <p class="card-desc">AI 可在可读写目录内开发，只读参考目录自动拦截写入。</p>
        </div>
        <button type="button" class="btn btn-sm btn-primary" @click="pickerOpen = true">
          + 添加目录
        </button>
      </div>
      <ul class="list">
        <li v-if="!workspaceEntries.length" class="list-empty">尚未添加工作目录</li>
        <li v-for="ws in workspaceEntries" :key="ws.path" class="list-item">
          <div style="min-width: 0; flex: 1;">
            <div class="row" style="gap: 6px;">
              <code style="word-break: break-all;">{{ ws.path }}</code>
              <span v-if="ws.isPrimary" class="badge badge-accent">主目录</span>
              <span class="badge" :class="ws.access === 'readonly' ? 'badge-warn' : 'badge-ok'">
                {{ ws.access === "readonly" ? "只读" : "读写" }}
              </span>
            </div>
          </div>
          <div class="row">
            <button
              v-if="!ws.isPrimary && ws.access === 'readwrite'"
              type="button"
              class="btn btn-sm btn-ghost"
              @click="wsAction({ action: 'set_primary', path: ws.path }, '已设为主目录')"
            >
              设为主目录
            </button>
            <button
              type="button"
              class="btn btn-sm btn-ghost"
              @click="
                wsAction(
                  {
                    action: 'set_access',
                    path: ws.path,
                    access: ws.access === 'readonly' ? 'readwrite' : 'readonly',
                  },
                  '已更新目录权限',
                )
              "
            >
              {{ ws.access === "readonly" ? "改为读写" : "改为只读" }}
            </button>
            <button
              type="button"
              class="btn btn-sm btn-ghost"
              @click="wsAction({ action: 'remove', path: ws.path }, '已移除目录')"
            >
              移除
            </button>
          </div>
        </li>
      </ul>
    </section>

    <!-- Tasks & Recovery Card -->
    <section class="card stack-sm">
      <div class="row-between">
        <div class="subtabs">
          <button
            type="button"
            class="subtab"
            :class="{ active: activeBottomTab === 'tasks' }"
            @click="activeBottomTab = 'tasks'"
          >
            后台任务（{{ store.runningTasksCount }} 运行中）
          </button>
          <button
            type="button"
            class="subtab"
            :class="{ active: activeBottomTab === 'history' }"
            @click="activeBottomTab = 'history'"
          >
            执行历史（{{ auditEvents.length }}）
          </button>
          <button
            type="button"
            class="subtab"
            :class="{ active: activeBottomTab === 'recovery' }"
            @click="activeBottomTab = 'recovery'"
          >
            快照与恢复（{{ store.recoveryData.snapshots?.length || 0 }}）
          </button>
        </div>
        <button
          v-if="activeBottomTab === 'tasks' && store.runningTasksCount > 0"
          type="button"
          class="btn btn-sm btn-danger"
          @click="killTask()"
        >
          终止全部
        </button>
        <button
          v-else-if="activeBottomTab === 'history'"
          type="button"
          class="btn btn-sm btn-ghost"
          :disabled="auditRefreshing"
          @click="refreshAuditHistory"
        >
          {{ auditRefreshing ? "刷新中…" : "刷新记录" }}
        </button>
      </div>

      <template v-if="activeBottomTab === 'tasks'">
        <ul class="list">
          <li v-if="!store.tasksJobs.length" class="list-empty">当前无后台任务记录</li>
          <li v-for="job in store.tasksJobs" :key="job.job_id" class="list-item">
            <div style="min-width: 0; flex: 1;">
              <div class="row">
                <code style="font-size: 12px;">{{ job.command || job.job_id }}</code>
                <span class="badge" :class="job.running ? 'badge-ok' : ''">
                  {{ job.running ? "运行中" : job.status || "已结束" }}
                </span>
              </div>
              <div v-if="job.cwd" style="font-size: 11.5px; color: var(--ink-muted);">{{ job.cwd }}</div>
            </div>
            <button
              v-if="job.running"
              type="button"
              class="btn btn-sm btn-danger"
              @click="killTask(job.job_id)"
            >
              终止
            </button>
          </li>
        </ul>
      </template>

      <template v-else-if="activeBottomTab === 'history'">
        <div class="row" style="gap: 8px;">
          <input
            v-model="auditQuery"
            type="search"
            class="input flex-1"
            placeholder="搜索操作名、工具名、路径或报错信息…"
          />
          <label class="row" style="font-size: 12.5px; color: var(--ink-secondary); cursor: pointer;">
            <input v-model="auditOnlyIssues" type="checkbox" />
            <span>仅看异常 / 拦截</span>
          </label>
        </div>
        <ul class="list">
          <li v-if="!auditEvents.length" class="list-empty">
            暂无最近工具与命令执行记录；AI 调用工具后将在此显示。
          </li>
          <li v-else-if="!filteredAuditEvents.length" class="list-empty">
            没有匹配当前筛选条件的执行记录
          </li>
          <li
            v-for="(ev, idx) in filteredAuditEvents"
            :key="ev.call_id || `${ev.time_text || ''}-${ev.tool || ''}-${idx}`"
            class="list-item"
          >
            <div style="min-width: 0; flex: 1;">
              <div class="row" style="gap: 6px;">
                <span
                  class="badge"
                  :class="ev.ok ? 'badge-ok' : ev.blocked ? 'badge-warn' : 'badge-danger'"
                >
                  {{ ev.status_label || (ev.ok ? "正常完成" : ev.blocked ? "安全拦截" : "执行异常") }}
                </span>
                <strong style="font-size: 13px;">{{ ev.title_zh || ev.tool || "-" }}</strong>
                <code
                  v-if="ev.tool && ev.tool !== ev.title_zh"
                  style="font-size: 11.5px; color: var(--ink-muted);"
                >
                  {{ ev.tool }}
                </code>
              </div>
              <div style="font-size: 11.5px; color: var(--ink-muted); margin-top: 2px; word-break: break-all;">
                <span>时间：{{ ev.time_text || "-" }}</span>
                <span> · 耗时 {{ ev.duration_ms ?? 0 }} ms</span>
                <span v-if="ev.caller"> · 调用方：{{ ev.caller }}</span>
                <span v-if="ev.target_path"> · 路径：<code>{{ ev.target_path }}</code></span>
              </div>
              <div
                v-if="!ev.ok && ev.error"
                style="font-size: 11.5px; color: var(--danger); margin-top: 2px; word-break: break-word;"
              >
                说明：{{ ev.error }}
              </div>
            </div>
          </li>
        </ul>
      </template>

      <template v-else>
        <div class="grid-2">
          <div class="stack-sm">
            <div class="field-label" style="margin: 0;">最近文件快照（可撤回）</div>
            <ul class="list">
              <li v-if="!(store.recoveryData.snapshots || []).length" class="list-empty">暂无文件快照</li>
              <li v-for="sn in (store.recoveryData.snapshots || []).slice(0, 12)" :key="sn.path" class="list-item">
                <div style="min-width: 0; flex: 1;">
                  <div class="mono" style="font-size: 12px; word-break: break-all;">{{ sn.path }}</div>
                  <div style="font-size: 11px; color: var(--ink-muted);">{{ sn.op }} · {{ sn.latest_at }}</div>
                </div>
                <div class="row">
                  <button type="button" class="btn btn-sm btn-ghost" @click="viewDiff(sn)">差异</button>
                  <button type="button" class="btn btn-sm" @click="undoFile(sn.path)">撤回</button>
                </div>
              </li>
            </ul>
          </div>
          <div class="stack-sm">
            <div class="field-label" style="margin: 0;">安全回收箱</div>
            <ul class="list">
              <li v-if="!(store.recoveryData.trash_items || []).length" class="list-empty">回收箱为空</li>
              <li v-for="tr in (store.recoveryData.trash_items || []).slice(0, 12)" :key="tr.trash_id" class="list-item">
                <div style="min-width: 0; flex: 1;">
                  <div class="mono" style="font-size: 12px; word-break: break-all;">{{ tr.original_path || tr.path || tr.trash_id }}</div>
                  <div style="font-size: 11px; color: var(--ink-muted);">{{ tr.trashed_at }}</div>
                </div>
                <button type="button" class="btn btn-sm" @click="restoreTrash(tr.trash_id)">恢复</button>
              </li>
            </ul>
          </div>
        </div>
      </template>
    </section>

    <FolderPickerModal v-if="pickerOpen" :open="pickerOpen" @close="pickerOpen = false" />
    <DiffPreviewModal
      :open="diffModalOpen"
      :loading="diffLoading"
      :diff="diffData"
      :target-path="diffTargetPath"
      :fallback-time="diffFallbackTime"
      :undoing="diffUndoing"
      @close="closeDiffModal"
      @undo="undoFile"
    />
  </div>
</template>
