import { computed, reactive } from "vue";
import { apiGet, apiPost, syncCsrfToken } from "../api/client";
import type {
  CustomEnvData,
  EnvStatus,
  MainTab,
  PendingConsent,
  PollPayload,
  RecoveryData,
  SettingsCategory,
  SkillsState,
  StudioState,
  TaskJob,
  ToastItem,
} from "../types/studio";

const VALID_CATEGORIES: SettingsCategory[] = [
  "gateways",
  "auth",
  "security",
  "runtime",
  "agent",
  "system",
];

function computeEnvSig(es?: EnvStatus): string {
  if (!es) return "";
  return `${es.custom_env_updated_at || ""}:${es.custom_env_count || 0}:${es.custom_env_error || ""}`;
}

export const store = reactive({
  state: {} as StudioState,
  activeTab: "dashboard" as MainTab,
  settingsCategory: "gateways" as SettingsCategory,
  settingsQuery: "",
  pendingConsents: [] as PendingConsent[],
  toasts: [] as ToastItem[],
  customEnv: null as CustomEnvData | null,
  runningTasksCount: 0,
  tasksJobs: [] as TaskJob[],
  recoveryData: {} as RecoveryData,
  skillsState: {} as SkillsState,
  pollTimer: 0 as number,
  lastEnvSig: "" as string,
  envLoading: false,
  initialized: false,
  nextToastId: 1,
});

export function toast(message: string, kind: "ok" | "error" | "info" = "ok"): void {
  const id = store.nextToastId++;
  store.toasts.push({ id, message, kind });
  window.setTimeout(() => {
    const idx = store.toasts.findIndex((t) => t.id === id);
    if (idx >= 0) store.toasts.splice(idx, 1);
  }, kind === "error" ? 4500 : 2800);
}

export function dismissToast(id: number): void {
  const idx = store.toasts.findIndex((t) => t.id === id);
  if (idx >= 0) store.toasts.splice(idx, 1);
}

export function formatEnvStatusSummary(es?: EnvStatus | null, isInitial = false): string {
  if (!es) return "宿主机环境快照加载中…";
  const hostPart = es.host_env_loaded
    ? `宿主机快照已缓存 ${es.host_env_count || 0} 项${es.host_env_shell ? `（${es.host_env_shell}）` : ""}`
    : isInitial
      ? "宿主机快照正在启动加载中…"
      : "宿主机快照未加载";
  const iv = Number(es.auto_refresh_interval_sec || 0);
  const refreshPart =
    iv > 0
      ? iv % 60 === 0
        ? ` · 每 ${iv / 60} 分钟自动刷新`
        : ` · 每 ${iv} 秒自动刷新`
      : "";
  const customPart = ` · 自定义文件 ${es.custom_env_count || 0} 项${es.custom_env_file ? `（${es.custom_env_file}）` : ""}`;
  return hostPart + refreshPart + customPart;
}

export async function loadCustomEnv(force = false): Promise<void> {
  if (store.state.locked || store.envLoading) return;
  const sig = computeEnvSig(store.state.env_status);
  if (!force && sig && sig === store.lastEnvSig && store.customEnv !== null) return;
  store.envLoading = true;
  try {
    const res = await apiGet<{ env_status?: EnvStatus; custom_env?: CustomEnvData }>(
      "/api/studio/env",
    );
    if (res.ok) {
      if (res.env_status) {
        store.state.env_status = res.env_status;
        store.lastEnvSig = computeEnvSig(res.env_status);
      } else {
        store.lastEnvSig = sig;
      }
      if (res.custom_env) store.customEnv = res.custom_env;
    }
  } finally {
    store.envLoading = false;
  }
}

export function applyState(doc: Partial<StudioState> | null | undefined): void {
  if (!doc || typeof doc !== "object") return;
  const prevLocked = store.state.locked;
  store.state = { ...store.state, ...doc };
  if (doc.csrf_token) syncCsrfToken(doc.csrf_token);
  if (doc.tasks?.jobs) store.tasksJobs = doc.tasks.jobs;
  if (typeof doc.tasks?.running_count === "number") {
    store.runningTasksCount = doc.tasks.running_count;
  }
  if (doc.recovery) store.recoveryData = doc.recovery;
  if (doc.skills) store.skillsState = doc.skills;
  if (doc.flash_notice) toast(doc.flash_notice, "ok");
  if (doc.flash_error) toast(doc.flash_error, "error");
  if (doc.locked) {
    store.pendingConsents = [];
    store.customEnv = null;
    store.lastEnvSig = "";
    return;
  }
  const shouldLoadEnv =
    doc.env_status !== undefined || (prevLocked === true && doc.locked === false);
  if (shouldLoadEnv) {
    const sig = computeEnvSig(store.state.env_status);
    if (!store.lastEnvSig || sig !== store.lastEnvSig || store.customEnv === null) {
      void loadCustomEnv(prevLocked === true);
    }
  }
}

export async function refreshState(): Promise<StudioState> {
  const res = await apiGet<StudioState>("/api/studio/state");
  if (res.ok) applyState(res);
  return store.state;
}

export async function unlockStudio(password: string): Promise<{ ok: boolean; error?: string }> {
  const res = await apiPost<StudioState>("/api/studio/unlock", {
    owner_password: password,
  });
  if (!res.ok) {
    return { ok: false, error: res.error || "密码不正确" };
  }
  applyState({ ...res, locked: false, unlocked: true });
  toast(res.message || "管理会话已解锁", "ok");
  void loadCustomEnv(true);
  startPolling();
  return { ok: true };
}

export async function lockStudio(): Promise<void> {
  await apiPost("/api/studio/lock", {});
  store.state.locked = true;
  store.state.unlocked = false;
  store.pendingConsents = [];
  await refreshState();
  toast("已锁定管理会话", "info");
}

export async function pollOnce(): Promise<void> {
  if (store.state.locked) return;
  try {
    const res = await apiGet<PollPayload>("/api/studio/poll");
    if (!res.ok) {
      if (res.locked || res._httpStatus === 403) {
        await refreshState();
      }
      return;
    }
    const prevRev = store.state.state_revision;
    if (Array.isArray(res.pending_consents)) {
      store.pendingConsents = res.pending_consents;
    }
    if (typeof res.running_tasks_count === "number") {
      store.runningTasksCount = res.running_tasks_count;
    }
    if (res.status_kind) store.state.status_kind = res.status_kind;
    if (res.status_text) store.state.status_text = res.status_text;
    if (res.safety_mode) store.state.safety_mode = res.safety_mode;
    if (res.safety_mode_label) store.state.safety_mode_label = res.safety_mode_label;
    if (res.gateways) {
      store.state.gateways = res.gateways;
      if (store.state.connection) {
        store.state.connection.gateways = res.gateways;
      }
    }
    if (res.selected_gateway !== undefined) store.state.selected_gateway = res.selected_gateway;
    if (res.display_gateway_id !== undefined) {
      store.state.display_gateway_id = res.display_gateway_id;
    }
    if (res.enabled_gateway_ids) store.state.enabled_gateway_ids = res.enabled_gateway_ids;
    if (res.ready_gateway_ids) store.state.ready_gateway_ids = res.ready_gateway_ids;
    if (res.public_https_ready !== undefined) {
      store.state.public_https_ready = res.public_https_ready;
    }
    if (res.mcp_url !== undefined) store.state.mcp_url = res.mcp_url;
    if (res.dynamic_pair_code !== undefined) {
      store.state.dynamic_pair_code = res.dynamic_pair_code;
      if (store.state.connection) {
        store.state.connection.dynamic_pair_code = res.dynamic_pair_code;
      }
    }
    if (res.consent_pair_code !== undefined) {
      store.state.consent_pair_code = res.consent_pair_code;
      if (store.state.connection) {
        store.state.connection.consent_pair_code = res.consent_pair_code;
      }
    }
    if (res.authorized_sessions) {
      store.state.authorized_sessions = res.authorized_sessions;
      store.state.authorized_sessions_count =
        res.authorized_sessions_count ?? res.authorized_sessions.length;
      if (store.state.connection) {
        store.state.connection.authorized_sessions = res.authorized_sessions;
        store.state.connection.authorized_sessions_count =
          res.authorized_sessions_count ?? res.authorized_sessions.length;
      }
    }
    if (res.mindboard_policy) store.state.mindboard_policy = res.mindboard_policy;
    if (res.state_revision !== undefined && String(res.state_revision) !== String(prevRev)) {
      await refreshState();
    }
  } catch {
    // Transient network error during background poll
  }
}

function hasActiveTransitionGateway(): boolean {
  const map = store.state.gateways || store.state.connection?.gateways || {};
  for (const gw of Object.values(map)) {
    if (!gw || !gw.enabled) continue;
    if (gw.status === "downloading" || gw.status === "starting" || gw.status === "connecting") {
      return true;
    }
    const subs = gw.subchannels || {};
    for (const sc of Object.values(subs)) {
      if (sc?.enabled && (sc.status === "downloading" || sc.status === "starting" || sc.status === "connecting")) {
        return true;
      }
    }
  }
  return false;
}

export function startPolling(): void {
  if (store.pollTimer) window.clearTimeout(store.pollTimer);
  const tick = async (): Promise<void> => {
    await pollOnce();
    if (store.state.locked) return;
    const delay = hasActiveTransitionGateway() ? 1200 : 4000;
    store.pollTimer = window.setTimeout(() => {
      void tick();
    }, delay);
  };
  store.pollTimer = window.setTimeout(() => {
    void tick();
  }, hasActiveTransitionGateway() ? 1200 : 4000);
}

export function openSettings(category: SettingsCategory = "gateways"): void {
  store.activeTab = "settings";
  store.settingsCategory = VALID_CATEGORIES.includes(category) ? category : "gateways";
  window.history.replaceState(null, "", `#settings/${store.settingsCategory}`);
}

export function openDashboard(): void {
  store.activeTab = "dashboard";
  window.history.replaceState(null, "", window.location.pathname + window.location.search);
}

export function initStudioStore(): void {
  if (store.initialized) return;
  store.initialized = true;
  const bootEl = document.getElementById("studio-boot-data");
  if (bootEl && bootEl.textContent) {
    try {
      const boot = JSON.parse(bootEl.textContent) as StudioState;
      applyState(boot);
    } catch {
      // Ignore malformed boot payload
    }
  }
  const hash = String(window.location.hash || "");
  if (hash.startsWith("#settings")) {
    const seg = (hash.split("/")[1] || "gateways") as SettingsCategory;
    store.activeTab = "settings";
    store.settingsCategory = VALID_CATEGORIES.includes(seg) ? seg : "gateways";
  }
  if (!store.state.locked) {
    void loadCustomEnv(false);
    startPolling();
  }
}

export function useStudioStore() {
  const isLocked = computed(() => Boolean(store.state.locked));
  const isLoopback = computed(() => store.state.is_loopback !== false);
  const isReadonly = computed(() => store.state.safety_mode === "readonly");
  const isExecLocked = computed(
    () => store.state.safety_mode === "readonly" || store.state.safety_mode === "edit_only",
  );
  const gatewaysMap = computed(
    () => store.state.gateways || store.state.connection?.gateways || {},
  );
  const activeGatewayId = computed(
    () =>
      store.state.display_gateway_id ||
      store.state.selected_gateway ||
      store.state.connection?.display_gateway_id ||
      "instant",
  );
  const activeMcpUrl = computed(
    () => store.state.mcp_url || store.state.connection?.mcp_url || "",
  );
  const pairCode = computed(
    () =>
      store.state.consent_pair_code ||
      store.state.dynamic_pair_code ||
      store.state.connection?.consent_pair_code ||
      store.state.connection?.pair_code ||
      "",
  );
  return {
    store,
    isLocked,
    isLoopback,
    isReadonly,
    isExecLocked,
    gatewaysMap,
    activeGatewayId,
    activeMcpUrl,
    pairCode,
  };
}
