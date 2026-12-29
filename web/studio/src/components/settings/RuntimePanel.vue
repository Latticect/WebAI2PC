<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { apiPost } from "../../api/client";
import {
  applyState,
  formatEnvStatusSummary,
  loadCustomEnv,
  toast,
  useStudioStore,
} from "../../stores/studio";
import type { CustomEnvData, EnvStatus, WorkspacesState } from "../../types/studio";

defineProps<{ expandAdvanced?: boolean }>();
const { store } = useStudioStore();

const envKey = ref("");
const envVal = ref("");
const envValPlaceholder = ref("变量值（编辑已有键时直接输入新值覆盖）");
const envMsg = ref("");
const envMsgWarn = ref(false);
const refreshingEnv = ref(false);
const savingEnv = ref(false);
const clearArmed = ref(false);
let clearTimer = 0;

const pythonInput = ref("");

const conn = computed(() => store.state.connection || {});
const ws = computed(() => store.state.workspaces || {});
const envSummary = computed(() => formatEnvStatusSummary(store.state.env_status, true));
const customEnvEntries = computed(() => {
  const varsObj = store.customEnv?.vars || {};
  return Object.keys(varsObj)
    .sort()
    .map((k) => ({ key: k, value: String(varsObj[k] ?? "") }));
});
const pythonCandidates = computed(() =>
  (ws.value.python_candidates || []).map((c) =>
    typeof c === "string" ? { path: c, label: c } : { path: c.path, label: c.label || c.path },
  ),
);

function setEnvFeedback(text: string, isWarn = false): void {
  envMsg.value = text;
  envMsgWarn.value = isWarn;
}

async function refreshEnv(): Promise<void> {
  refreshingEnv.value = true;
  try {
    const res = await apiPost<{ env_status?: EnvStatus; custom_env?: CustomEnvData }>(
      "/api/studio/env/refresh",
      {},
    );
    if (!res.ok) {
      const err = res.error || res.message || "刷新环境变量失败";
      setEnvFeedback(err, true);
      toast(err, "error");
      return;
    }
    if (res.env_status) store.state.env_status = res.env_status;
    if (res.custom_env) store.customEnv = res.custom_env;
    const msg = res.message || "已刷新环境变量";
    setEnvFeedback(msg, Boolean(res.env_status?.host_env_error));
    toast(msg, "ok");
  } finally {
    refreshingEnv.value = false;
  }
}

async function saveCustomEnv(): Promise<void> {
  const k = envKey.value.trim();
  if (!k) {
    toast("请先输入环境变量名", "error");
    return;
  }
  savingEnv.value = true;
  try {
    const res = await apiPost<{ env_status?: EnvStatus; custom_env?: CustomEnvData }>(
      "/api/studio/env",
      { action: "set", vars: { [k]: envVal.value } },
    );
    if (!res.ok) {
      const err = res.error || res.message || "保存环境变量失败";
      setEnvFeedback(err, true);
      toast(err, "error");
      return;
    }
    if (res.env_status) store.state.env_status = res.env_status;
    if (res.custom_env) store.customEnv = res.custom_env;
    envKey.value = "";
    envVal.value = "";
    envValPlaceholder.value = "变量值（编辑已有键时直接输入新值覆盖）";
    const okMsg = `已保存自定义环境变量：${k}`;
    setEnvFeedback(okMsg, false);
    toast(okMsg, "ok");
  } finally {
    savingEnv.value = false;
  }
}

function editCustomEnv(key: string): void {
  envKey.value = key;
  envVal.value = "";
  envValPlaceholder.value = `输入 ${key} 的新值以覆盖（不回填脱敏值）`;
  document.getElementById("custom-env-val-input")?.focus();
}

async function deleteCustomEnv(key: string): Promise<void> {
  const res = await apiPost<{ env_status?: EnvStatus; custom_env?: CustomEnvData }>(
    "/api/studio/env",
    { action: "unset", keys: [key] },
  );
  if (!res.ok) {
    const err = res.error || res.message || "删除环境变量失败";
    setEnvFeedback(err, true);
    toast(err, "error");
    return;
  }
  if (res.env_status) store.state.env_status = res.env_status;
  if (res.custom_env) store.customEnv = res.custom_env;
  const okMsg = `已删除自定义环境变量：${key}`;
  setEnvFeedback(okMsg, false);
  toast(okMsg, "ok");
}

async function clearAllCustomEnv(): Promise<void> {
  if (!clearArmed.value) {
    clearArmed.value = true;
    if (clearTimer) window.clearTimeout(clearTimer);
    clearTimer = window.setTimeout(() => {
      clearArmed.value = false;
    }, 4000);
    return;
  }
  clearArmed.value = false;
  if (clearTimer) window.clearTimeout(clearTimer);
  const res = await apiPost<{ env_status?: EnvStatus; custom_env?: CustomEnvData }>(
    "/api/studio/env",
    { action: "clear" },
  );
  if (!res.ok) {
    const err = res.error || res.message || "清空环境变量失败";
    setEnvFeedback(err, true);
    toast(err, "error");
    return;
  }
  if (res.env_status) store.state.env_status = res.env_status;
  if (res.custom_env) store.customEnv = res.custom_env;
  setEnvFeedback("已清空全部自定义环境变量。", false);
  toast("已清空全部自定义环境变量", "ok");
}

async function savePython(target?: string): Promise<void> {
  const res = await apiPost<{ workspaces?: WorkspacesState }>("/api/studio/workspace", {
    action: "set_python",
    python_path: (target !== undefined ? target : pythonInput.value).trim(),
  });
  if (!res.ok) return toast(res.error || "保存解释器路径失败", "error");
  applyState(res);
  pythonInput.value = res.workspaces?.python_path || pythonInput.value;
  toast(res.message || "已保存 Python 解释器路径", "ok");
}

async function setRuntimePref(patch: Record<string, unknown>): Promise<void> {
  const res = await apiPost("/api/studio/connection", {
    action: "set_runtime_prefs",
    ...patch,
  });
  if (!res.ok) return toast(res.error || "更新运行行为失败", "error");
  applyState(res);
  toast(res.message || "已更新运行行为", "ok");
}

onMounted(() => {
  pythonInput.value = ws.value.python_path || "";
  void loadCustomEnv(false);
});
</script>

<template>
  <div class="stack">
    <!-- Environment Variables -->
    <section class="card stack-sm">
      <div class="row-between">
        <div>
          <h3 class="card-title">命令执行环境变量</h3>
          <p id="studio-env-sub" class="card-desc">{{ envSummary }}</p>
        </div>
        <button
          id="refresh-env-btn"
          type="button"
          class="btn btn-sm"
          :disabled="refreshingEnv"
          @click="refreshEnv"
        >
          {{ refreshingEnv ? "正在刷新…" : "刷新环境变量" }}
        </button>
      </div>

      <div
        v-if="envMsg"
        id="studio-env-status-box"
        class="callout"
        :class="envMsgWarn ? 'callout-warn' : 'callout-ok'"
      >
        {{ envMsg }}
      </div>

      <div id="studio-custom-env-panel" class="stack-sm">
        <div class="row-between">
          <span class="field-label" style="margin: 0;">
            自定义环境变量（<code>custom_env.json</code>，优先于宿主机快照；列表按脱敏规则显示）
          </span>
          <button
            v-show="customEnvEntries.length > 0"
            id="clear-custom-env-btn"
            type="button"
            class="btn btn-sm btn-danger"
            @click="clearAllCustomEnv"
          >
            {{ clearArmed ? "确认清空全部？" : "清空全部" }}
          </button>
        </div>

        <form class="row" @submit.prevent="saveCustomEnv">
          <input
            id="custom-env-key-input"
            v-model="envKey"
            type="text"
            class="input"
            style="flex: 1 1 160px;"
            maxlength="128"
            placeholder="变量名（如 HTTP_PROXY、NODE_ENV）"
            autocomplete="off"
          />
          <input
            id="custom-env-val-input"
            v-model="envVal"
            type="text"
            class="input"
            style="flex: 2 1 220px;"
            :placeholder="envValPlaceholder"
            autocomplete="off"
          />
          <button
            id="save-custom-env-btn"
            type="submit"
            class="btn btn-primary btn-sm"
            :disabled="savingEnv"
          >
            {{ savingEnv ? "保存中…" : "新增 / 更新" }}
          </button>
        </form>

        <ul id="studio-custom-env-list" class="list">
          <li v-if="!customEnvEntries.length" class="list-empty">
            暂无自定义环境变量（可在此新增，或由 AI 通过 get_status 写入 custom_env.json）。
          </li>
          <li v-for="item in customEnvEntries" :key="item.key" class="list-item">
            <div style="min-width: 0; flex: 1; display: flex; gap: 6px; flex-wrap: wrap; align-items: baseline;">
              <code>{{ item.key }}</code>
              <span style="color: var(--ink-muted);">=</span>
              <span style="color: var(--ink-secondary); word-break: break-all; font-size: 12.5px;">{{ item.value }}</span>
            </div>
            <div class="row">
              <button type="button" class="btn btn-sm" @click="editCustomEnv(item.key)">修改</button>
              <button type="button" class="btn btn-sm btn-ghost" @click="deleteCustomEnv(item.key)">删除</button>
            </div>
          </li>
        </ul>
      </div>
    </section>

    <!-- Python Interpreter -->
    <section class="card stack-sm">
      <div>
        <h3 class="card-title">默认 Python / Conda 解释器</h3>
        <p class="card-desc">留空时自动探测当前项目 .venv 或系统 Python。</p>
      </div>
      <div class="row">
        <input
          v-model="pythonInput"
          type="text"
          class="input flex-1"
          placeholder="填写解释器路径或项目 .venv 目录"
          @keydown.enter.prevent="savePython()"
        />
        <button type="button" class="btn btn-sm btn-primary" @click="savePython()">保存路径</button>
      </div>
      <div v-if="pythonCandidates.length" class="row">
        <button
          v-for="cand in pythonCandidates.slice(0, 6)"
          :key="cand.path"
          type="button"
          class="pill-btn"
          @click="savePython(cand.path)"
        >
          {{ cand.label }}
        </button>
      </div>
    </section>

    <!-- System runtime behaviors -->
    <section class="card">
      <h3 class="card-title" style="margin-bottom: 6px;">系统运行行为</h3>
      <label class="setting-row">
        <div>
          <div class="setting-row-title">开机自动启动</div>
          <div class="setting-row-sub">下次开机自动在后台拉起本地服务与已开启网关。</div>
        </div>
        <input
          type="checkbox"
          class="switch"
          :checked="Boolean(conn.autostart_enabled)"
          @change="setRuntimePref({ autostart: ($event.target as HTMLInputElement).checked })"
        />
      </label>
      <label class="setting-row">
        <div>
          <div class="setting-row-title">插电防自动休眠</div>
          <div class="setting-row-sub">外接电源时阻止系统睡眠（笔记本物理合盖仍会由硬件断网）。</div>
        </div>
        <input
          type="checkbox"
          class="switch"
          :checked="Boolean(conn.keep_awake)"
          @change="setRuntimePref({ keep_awake: ($event.target as HTMLInputElement).checked })"
        />
      </label>
      <label class="setting-row">
        <div>
          <div class="setting-row-title">显示系统托盘状态图标</div>
          <div class="setting-row-sub">在系统托盘显示在线灯与快捷菜单（仅桌面端有效）。</div>
        </div>
        <input
          type="checkbox"
          class="switch"
          :checked="Boolean(conn.tray_enabled)"
          @change="setRuntimePref({ tray_enabled: ($event.target as HTMLInputElement).checked })"
        />
      </label>
    </section>
  </div>
</template>
