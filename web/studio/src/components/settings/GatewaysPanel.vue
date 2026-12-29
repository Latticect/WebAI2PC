<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { apiGet, apiPost, copyToClipboard } from "../../api/client";
import { applyState, pollOnce, toast, useStudioStore } from "../../stores/studio";
import {
  dotColor,
  isTransitionStatus,
  resolveChannels,
  type ServiceChannel,
} from "../../utils/channels";

defineProps<{ expandAdvanced?: boolean }>();
const { store, gatewaysMap, isLoopback } = useStudioStore();

type ServiceOp = "start" | "stop" | "restart";

interface ServiceLogInfo {
  service_id: string;
  log_source: string;
  log_tail: string[];
}

const cfSubtab = ref<"cf_quick" | "cf_workers" | "cf_tunnel">("cf_quick");
const openLogs = ref<Record<string, boolean>>({});
const serviceLogs = ref<Record<string, ServiceLogInfo>>({});
const logsLoading = ref(false);
const busyKey = ref("");
const pendingStarts = ref<Record<string, number>>({});

const cfApiToken = ref("");
const cfCustomDomain = ref("");
const cfAccountId = ref("");
const tunnelToken = ref("");
const cfTunnelUrl = ref("");
const customUrl = ref("");

const conn = computed(() => store.state.connection || {});
const shEntry = computed(() => gatewaysMap.value.self_hosted);
const isCfTunnelActiveMode = computed(() => shEntry.value?.submode === "cloudflare_token");

function isPendingStart(channel: ServiceChannel): boolean {
  const ts = pendingStarts.value[channel];
  return Boolean(ts && Date.now() - ts < 15000);
}

function clearPendingStart(channel: ServiceChannel): void {
  if (channel in pendingStarts.value) {
    const next = { ...pendingStarts.value };
    delete next[channel];
    pendingStarts.value = next;
  }
}

function startBtnText(channel: ServiceChannel, rawStatus?: string): string {
  if (rawStatus === "downloading") return "下载中…";
  if (busyKey.value === `${channel}:start` || rawStatus === "starting" || isPendingStart(channel)) {
    return "启动中…";
  }
  return "启动";
}

const resolved = computed(() => resolveChannels(gatewaysMap.value, isPendingStart));
const opensshState = computed(() => resolved.value.openssh);
const cfQuickState = computed(() => resolved.value.cfQuick);
const cfWorkersState = computed(() => resolved.value.cfWorkers);
const cfTunnelState = computed(() => resolved.value.cfTunnel);
const selfHostedState = computed(() => resolved.value.selfHosted);
const cfHeaderBadge = computed(() => resolved.value.cfHeaderBadge);

watch(
  () => resolved.value.selfHosted.configuredUrl,
  (val) => {
    if (val && !customUrl.value) {
      customUrl.value = val;
    }
  },
  { immediate: true },
);

watch(
  () => [
    opensshState.value.rawStatus,
    cfQuickState.value.rawStatus,
    cfWorkersState.value.rawStatus,
    cfTunnelState.value.rawStatus,
    selfHostedState.value.rawStatus,
  ],
  () => {
    const instEntry = gatewaysMap.value.instant;
    const wdEntry = gatewaysMap.value.workers_dev;
    const entries: Array<[ServiceChannel, string | undefined]> = [
      ["openssh", instEntry?.subchannels?.srv_us?.status || instEntry?.status],
      ["cf_quick", instEntry?.subchannels?.trycloudflare?.status || instEntry?.status],
      ["cf_workers", wdEntry?.status],
      ["cf_tunnel", shEntry.value?.status],
      ["self_hosted", shEntry.value?.status],
    ];
    for (const [ch, backendSt] of entries) {
      if (isPendingStart(ch) && backendSt && ["ready", "downloading", "starting", "connecting", "error"].includes(backendSt)) {
        clearPendingStart(ch);
      }
    }
  },
);

async function controlChannel(channel: ServiceChannel, op: ServiceOp): Promise<void> {
  busyKey.value = `${channel}:${op}`;
  if (op === "start" || op === "restart") {
    pendingStarts.value = { ...pendingStarts.value, [channel]: Date.now() };
  } else {
    clearPendingStart(channel);
  }
  try {
    const res = await apiPost("/api/studio/connection", {
      action: "channel_control",
      channel,
      op,
    });
    if (!res.ok) {
      clearPendingStart(channel);
      toast(res.error || "操作通道失败", "error");
      return;
    }
    applyState(res);
    toast(res.message || "通道指令已执行", "ok");
    if (op === "start" || op === "restart") {
      window.setTimeout(() => {
        void pollOnce();
      }, 700);
    }
    if (openLogs.value[channel]) {
      await fetchLogs();
    }
  } finally {
    busyKey.value = "";
  }
}

async function fetchLogs(): Promise<void> {
  if (!isLoopback.value) {
    toast("日志仅允许在本机 127.0.0.1 回环查看", "info");
    return;
  }
  logsLoading.value = true;
  try {
    const res = await apiGet<{ services?: Record<string, ServiceLogInfo> }>(
      "/api/studio/gateway-debug",
    );
    if (!res.ok) {
      toast(res.error || "读取日志失败", "error");
      return;
    }
    if (res.services) {
      serviceLogs.value = res.services;
    }
  } finally {
    logsLoading.value = false;
  }
}

async function toggleLog(channel: ServiceChannel): Promise<void> {
  const next = !openLogs.value[channel];
  openLogs.value[channel] = next;
  if (next) await fetchLogs();
}

function formatLogText(channel: ServiceChannel): string {
  const info = serviceLogs.value[channel];
  if (!isLoopback.value) return "为防止敏感信息泄露，通道运行日志仅限本机 127.0.0.1 回环查看。";
  if (!info) return logsLoading.value ? "正在读取日志…" : "暂无日志输出。";
  const tail = info.log_tail || [];
  return tail.length ? tail.join("\n") : `（${info.log_source || "日志文件"} 暂无相关记录）`;
}

async function deployCf(): Promise<void> {
  if (!cfApiToken.value.trim()) return toast("请先填入 Cloudflare API 令牌", "error");
  busyKey.value = "cf_deploy";
  try {
    const res = await apiPost("/api/studio/gateway/cloudflare/deploy", {
      api_token: cfApiToken.value.trim(),
      custom_domain: cfCustomDomain.value.trim(),
      account_id: cfAccountId.value.trim(),
    });
    if (!res.ok) return toast(res.error || "部署 Cloudflare 网关失败", "error");
    cfApiToken.value = "";
    applyState(res);
    toast(res.message || "Cloudflare 网关已部署（API 令牌已销毁）", "ok");
  } finally {
    busyKey.value = "";
  }
}

async function saveCfDomain(): Promise<void> {
  const res = await apiPost("/api/studio/connection", {
    action: cfCustomDomain.value.trim()
      ? "save_workers_custom_domain"
      : "clear_workers_custom_domain",
    custom_domain: cfCustomDomain.value.trim(),
  });
  if (!res.ok) return toast(res.error || "保存域名失败", "error");
  applyState(res);
  toast(res.message || "已更新 Workers 自定义域名", "ok");
}

async function saveCfTunnel(): Promise<void> {
  const res = await apiPost("/api/studio/connection", {
    action: "save_gateway_config",
    gateway_id: "self_hosted",
    submode: "cloudflare_token",
    enabled: true,
    tunnel_token: tunnelToken.value.trim(),
    public_url: cfTunnelUrl.value.trim(),
  });
  if (!res.ok) return toast(res.error || "保存域名 Tunnel 配置失败", "error");
  tunnelToken.value = "";
  applyState(res);
  toast(res.message || "已保存并启动 Cloudflare 域名 Tunnel", "ok");
}

async function saveAndStartSelfHosted(): Promise<void> {
  const url = customUrl.value.trim();
  if (!url) return toast("请先填写外网 HTTPS 访问地址（例如 https://mcp.example.com）", "error");
  busyKey.value = "self_hosted:start";
  pendingStarts.value = { ...pendingStarts.value, self_hosted: Date.now() };
  try {
    const res = await apiPost("/api/studio/connection", {
      action: "channel_control",
      channel: "self_hosted",
      op: "start",
      public_url: url,
    });
    if (!res.ok) {
      clearPendingStart("self_hosted");
      return toast(res.error || "保存外网地址失败", "error");
    }
    applyState(res);
    toast(res.message || "已保存并启动自有服务外网地址", "ok");
    window.setTimeout(() => {
      void pollOnce();
    }, 700);
  } finally {
    busyKey.value = "";
  }
}

async function copyText(t?: string): Promise<void> {
  if (!t) return;
  const ok = await copyToClipboard(t);
  toast(ok ? "已复制地址" : "复制失败", ok ? "ok" : "error");
}
</script>

<template>
  <div class="stack">
    <!-- Category 1: OpenSSH -->
    <section class="card stack-sm">
      <div class="row-between">
        <div>
          <h3 class="card-title">1. OpenSSH 穿透</h3>
          <p class="card-desc">内置 SSH 反向隧道（srv.us 中继），免登录即开即用，分配固定 HTTPS 地址。</p>
        </div>
        <span class="badge" :class="opensshState.status.cls" :title="opensshState.status.tip">
          {{ opensshState.status.label }}
        </span>
      </div>

      <div v-if="opensshState.url" class="url-box">
        <span class="url-text">{{ opensshState.url }}</span>
        <button type="button" class="btn btn-sm" @click="copyText(opensshState.url)">复制</button>
      </div>
      <div v-if="isTransitionStatus(opensshState.rawStatus)" class="callout callout-info">
        {{ opensshState.progress || (opensshState.rawStatus === "downloading" ? "正在下载 OpenSSH 通道组件…" : "正在启动 OpenSSH 穿透通道，请稍候…") }}
      </div>
      <div v-else-if="opensshState.error" class="callout callout-warn">{{ opensshState.error }}</div>

      <div class="row">
        <button type="button" class="btn btn-sm btn-primary" :disabled="opensshState.enabled || busyKey === 'openssh:start'" @click="controlChannel('openssh', 'start')">
          {{ startBtnText("openssh", opensshState.rawStatus) }}
        </button>
        <button type="button" class="btn btn-sm btn-danger" :disabled="!opensshState.enabled || busyKey === 'openssh:stop'" @click="controlChannel('openssh', 'stop')">
          停止
        </button>
        <button type="button" class="btn btn-sm" :disabled="busyKey === 'openssh:restart'" @click="controlChannel('openssh', 'restart')">
          重启
        </button>
        <button type="button" class="btn btn-sm btn-ghost" @click="toggleLog('openssh')">
          {{ openLogs.openssh ? "收起日志" : "查看日志" }}
        </button>
      </div>

      <div v-if="openLogs.openssh" class="stack-sm">
        <div class="row-between">
          <span class="field-label" style="margin: 0;">日志来源：<code>{{ serviceLogs.openssh?.log_source || "srvus.log" }}</code></span>
          <button v-if="isLoopback" type="button" class="btn btn-sm btn-ghost" :disabled="logsLoading" @click="fetchLogs">刷新日志</button>
        </div>
        <pre class="code-box">{{ formatLogText("openssh") }}</pre>
      </div>
    </section>

    <!-- Category 2: Cloudflare -->
    <section class="card stack-sm">
      <div class="row-between">
        <div>
          <h3 class="card-title">2. Cloudflare 穿透</h3>
          <p class="card-desc">集中管理 Cloudflare 临时穿透、固定网关（Workers）与自有域名 Tunnel，三者独立启停与查看日志。</p>
        </div>
        <span class="badge" :class="cfHeaderBadge.cls">
          {{ cfHeaderBadge.label }}
        </span>
      </div>

      <div class="subtabs" style="align-self: flex-start;">
        <button type="button" class="subtab" :class="{ active: cfSubtab === 'cf_quick' }" @click="cfSubtab = 'cf_quick'">
          临时穿透 <span v-if="cfQuickState.enabled" :style="{ color: dotColor(cfQuickState.rawStatus) }">●</span>
        </button>
        <button type="button" class="subtab" :class="{ active: cfSubtab === 'cf_workers' }" @click="cfSubtab = 'cf_workers'">
          固定网关 <span v-if="cfWorkersState.enabled" :style="{ color: dotColor(cfWorkersState.rawStatus) }">●</span>
        </button>
        <button type="button" class="subtab" :class="{ active: cfSubtab === 'cf_tunnel' }" @click="cfSubtab = 'cf_tunnel'">
          域名 Tunnel <span v-if="cfTunnelState.enabled" :style="{ color: dotColor(cfTunnelState.rawStatus) }">●</span>
        </button>
      </div>

      <!-- CF Quick -->
      <div v-if="cfSubtab === 'cf_quick'" class="stack-sm">
        <div class="row-between">
          <span style="font-size: 13px; color: var(--ink-secondary);">
            基于 <code>cloudflared</code> 免配置临时域名（<code>*.trycloudflare.com</code>），重启后地址会变化。
          </span>
          <span class="badge" :class="cfQuickState.status.cls" :title="cfQuickState.status.tip">
            {{ cfQuickState.status.label }}
          </span>
        </div>
        <div v-if="cfQuickState.url" class="url-box">
          <span class="url-text">{{ cfQuickState.url }}</span>
          <button type="button" class="btn btn-sm" @click="copyText(cfQuickState.url)">复制</button>
        </div>
        <div v-if="isTransitionStatus(cfQuickState.rawStatus)" class="callout callout-info">
          {{ cfQuickState.progress || (cfQuickState.rawStatus === "downloading" ? "正在下载 cloudflared 程序…" : "正在启动 Cloudflare 临时穿透，请稍候…") }}
        </div>
        <div v-else-if="cfQuickState.error" class="callout callout-warn">{{ cfQuickState.error }}</div>
        <div class="row">
          <button type="button" class="btn btn-sm btn-primary" :disabled="cfQuickState.enabled || busyKey === 'cf_quick:start'" @click="controlChannel('cf_quick', 'start')">
            {{ startBtnText("cf_quick", cfQuickState.rawStatus) }}
          </button>
          <button type="button" class="btn btn-sm btn-danger" :disabled="!cfQuickState.enabled || busyKey === 'cf_quick:stop'" @click="controlChannel('cf_quick', 'stop')">停止</button>
          <button type="button" class="btn btn-sm" :disabled="busyKey === 'cf_quick:restart'" @click="controlChannel('cf_quick', 'restart')">重启</button>
          <button type="button" class="btn btn-sm btn-ghost" @click="toggleLog('cf_quick')">{{ openLogs.cf_quick ? "收起日志" : "查看日志" }}</button>
        </div>
        <div v-if="openLogs.cf_quick" class="stack-sm">
          <div class="row-between">
            <span class="field-label" style="margin: 0;">日志来源：<code>{{ serviceLogs.cf_quick?.log_source || "cloudflared.log" }}</code></span>
            <button v-if="isLoopback" type="button" class="btn btn-sm btn-ghost" :disabled="logsLoading" @click="fetchLogs">刷新日志</button>
          </div>
          <pre class="code-box">{{ formatLogText("cf_quick") }}</pre>
        </div>
      </div>

      <!-- CF Workers -->
      <div v-else-if="cfSubtab === 'cf_workers'" class="stack-sm">
        <div class="row-between">
          <span style="font-size: 13px; color: var(--ink-secondary);">
            部署在本人 Cloudflare 账号的 Worker + Durable Object 固定地址。
          </span>
          <span class="badge" :class="cfWorkersState.status.cls" :title="cfWorkersState.status.tip">
            {{ cfWorkersState.status.label }}
          </span>
        </div>
        <div v-if="cfWorkersState.url" class="url-box">
          <span class="url-text">{{ cfWorkersState.url }}</span>
          <button type="button" class="btn btn-sm" @click="copyText(cfWorkersState.url)">复制</button>
        </div>
        <div v-if="isTransitionStatus(cfWorkersState.rawStatus)" class="callout callout-info">
          {{ cfWorkersState.progress || (cfWorkersState.rawStatus === "downloading" ? "正在下载组件…" : "正在启动 Cloudflare 固定网关，请稍候…") }}
        </div>
        <div v-else-if="cfWorkersState.error" class="callout callout-warn">{{ cfWorkersState.error }}</div>
        <div class="row">
          <button type="button" class="btn btn-sm btn-primary" :disabled="cfWorkersState.enabled || busyKey === 'cf_workers:start'" @click="controlChannel('cf_workers', 'start')">
            {{ startBtnText("cf_workers", cfWorkersState.rawStatus) }}
          </button>
          <button type="button" class="btn btn-sm btn-danger" :disabled="!cfWorkersState.enabled || busyKey === 'cf_workers:stop'" @click="controlChannel('cf_workers', 'stop')">停止</button>
          <button type="button" class="btn btn-sm" :disabled="busyKey === 'cf_workers:restart'" @click="controlChannel('cf_workers', 'restart')">重启</button>
          <button type="button" class="btn btn-sm btn-ghost" @click="toggleLog('cf_workers')">{{ openLogs.cf_workers ? "收起日志" : "查看日志" }}</button>
        </div>
        <div v-if="openLogs.cf_workers" class="stack-sm">
          <div class="row-between">
            <span class="field-label" style="margin: 0;">日志来源：<code>{{ serviceLogs.cf_workers?.log_source || "supervisor.log" }}</code></span>
            <button v-if="isLoopback" type="button" class="btn btn-sm btn-ghost" :disabled="logsLoading" @click="fetchLogs">刷新日志</button>
          </div>
          <pre class="code-box">{{ formatLogText("cf_workers") }}</pre>
        </div>
        <details class="advanced" :open="expandAdvanced">
          <summary>部署与自定义域名配置</summary>
          <div class="advanced-body stack-sm">
            <div class="grid-2">
              <div>
                <label class="field-label">Cloudflare API 令牌（部署后立即销毁）</label>
                <input v-model="cfApiToken" type="password" class="input" style="width: 100%;" placeholder="粘贴 API Token" autocomplete="off" />
              </div>
              <div>
                <label class="field-label">Account ID（多账号时填写）</label>
                <input v-model="cfAccountId" type="text" class="input" style="width: 100%;" placeholder="可选" />
              </div>
            </div>
            <div class="row">
              <input v-model="cfCustomDomain" type="text" class="input flex-1" :placeholder="conn.workers_dev_custom_domain || '自定义域名（可选，如 mcp.example.com）'" />
              <button type="button" class="btn btn-sm" @click="saveCfDomain">保存域名</button>
              <button type="button" class="btn btn-sm btn-primary" :disabled="busyKey === 'cf_deploy'" @click="deployCf">
                {{ busyKey === "cf_deploy" ? "部署中…" : "部署 Workers 网关" }}
              </button>
            </div>
          </div>
        </details>
      </div>

      <!-- CF Named Tunnel -->
      <div v-else class="stack-sm">
        <div class="row-between">
          <span style="font-size: 13px; color: var(--ink-secondary);">
            使用 Cloudflare Zero Trust 固定 Tunnel Token 绑定自有域名。
          </span>
          <span class="badge" :class="cfTunnelState.status.cls" :title="cfTunnelState.status.tip">
            {{ cfTunnelState.status.label }}
          </span>
        </div>
        <div v-if="cfTunnelState.url" class="url-box">
          <span class="url-text">{{ cfTunnelState.url }}</span>
          <button type="button" class="btn btn-sm" @click="copyText(cfTunnelState.url)">复制</button>
        </div>
        <div v-if="isTransitionStatus(cfTunnelState.rawStatus)" class="callout callout-info">
          {{ cfTunnelState.progress || (cfTunnelState.rawStatus === "downloading" ? "正在下载 cloudflared 程序…" : "正在启动 Cloudflare 域名 Tunnel，请稍候…") }}
        </div>
        <div v-else-if="cfTunnelState.error" class="callout callout-warn">{{ cfTunnelState.error }}</div>
        <div class="row">
          <button type="button" class="btn btn-sm btn-primary" :disabled="cfTunnelState.enabled || busyKey === 'cf_tunnel:start'" @click="controlChannel('cf_tunnel', 'start')">
            {{ startBtnText("cf_tunnel", cfTunnelState.rawStatus) }}
          </button>
          <button type="button" class="btn btn-sm btn-danger" :disabled="!cfTunnelState.enabled || busyKey === 'cf_tunnel:stop'" @click="controlChannel('cf_tunnel', 'stop')">停止</button>
          <button type="button" class="btn btn-sm" :disabled="busyKey === 'cf_tunnel:restart'" @click="controlChannel('cf_tunnel', 'restart')">重启</button>
          <button type="button" class="btn btn-sm btn-ghost" @click="toggleLog('cf_tunnel')">{{ openLogs.cf_tunnel ? "收起日志" : "查看日志" }}</button>
        </div>
        <div v-if="openLogs.cf_tunnel" class="stack-sm">
          <div class="row-between">
            <span class="field-label" style="margin: 0;">日志来源：<code>{{ serviceLogs.cf_tunnel?.log_source || "cloudflared.log" }}</code></span>
            <button v-if="isLoopback" type="button" class="btn btn-sm btn-ghost" :disabled="logsLoading" @click="fetchLogs">刷新日志</button>
          </div>
          <pre class="code-box">{{ formatLogText("cf_tunnel") }}</pre>
        </div>
        <details class="advanced" :open="expandAdvanced">
          <summary>Tunnel Token 与域名配置</summary>
          <div class="advanced-body stack-sm">
            <div class="row">
              <input v-model="tunnelToken" type="password" class="input flex-1" placeholder="Cloudflare Tunnel Token（eyJ...）" autocomplete="off" />
              <input v-model="cfTunnelUrl" type="text" class="input flex-1" placeholder="绑定公网 HTTPS 域名（如 https://mcp.example.com）" />
              <button type="button" class="btn btn-sm btn-primary" @click="saveCfTunnel">保存并启动</button>
            </div>
          </div>
        </details>
      </div>
    </section>

    <!-- Category 3: Self-hosted -->
    <section class="card stack-sm">
      <div class="row-between">
        <div>
          <h3 class="card-title">3. 自有服务</h3>
          <p class="card-desc">直接填写你的外网 HTTPS 访问地址，系统不再处理反向代理或 Caddy 部署。</p>
        </div>
        <span class="badge" :class="selfHostedState.status.cls" :title="selfHostedState.status.tip">
          {{ selfHostedState.status.label }}
        </span>
      </div>

      <div v-if="isCfTunnelActiveMode && shEntry?.enabled" class="callout callout-info">
        当前共享槽位正由「Cloudflare 穿透 → 域名 Tunnel」使用；保存并启动自有服务将切换为直接使用下方外网地址。
      </div>

      <div class="row">
        <input
          v-model="customUrl"
          type="url"
          class="input flex-1"
          placeholder="填写外网 HTTPS 访问地址（例如 https://mcp.example.com）"
        />
        <button
          v-if="selfHostedState.url || selfHostedState.configuredUrl"
          type="button"
          class="btn btn-sm"
          @click="copyText(selfHostedState.url || selfHostedState.configuredUrl)"
        >
          复制地址
        </button>
      </div>

      <div v-if="selfHostedState.url" class="url-box">
        <span class="url-text">{{ selfHostedState.url }}</span>
        <button type="button" class="btn btn-sm" @click="copyText(selfHostedState.url)">复制 MCP</button>
      </div>
      <div v-if="isTransitionStatus(selfHostedState.rawStatus)" class="callout callout-info">
        {{ selfHostedState.progress || "正在验证自有服务外网地址…" }}
      </div>
      <div v-else-if="selfHostedState.error" class="callout callout-warn">{{ selfHostedState.error }}</div>

      <div class="row">
        <button type="button" class="btn btn-sm btn-primary" :disabled="busyKey === 'self_hosted:start'" @click="saveAndStartSelfHosted">
          {{ busyKey === "self_hosted:start" ? "保存中…" : "保存并启动" }}
        </button>
        <button type="button" class="btn btn-sm btn-danger" :disabled="!selfHostedState.enabled || busyKey === 'self_hosted:stop'" @click="controlChannel('self_hosted', 'stop')">停止</button>
        <button type="button" class="btn btn-sm" :disabled="!selfHostedState.enabled || busyKey === 'self_hosted:restart'" @click="controlChannel('self_hosted', 'restart')">重启</button>
        <button type="button" class="btn btn-sm btn-ghost" @click="toggleLog('self_hosted')">{{ openLogs.self_hosted ? "收起日志" : "查看日志" }}</button>
      </div>

      <div v-if="openLogs.self_hosted" class="stack-sm">
        <div class="row-between">
          <span class="field-label" style="margin: 0;">日志来源：<code>{{ serviceLogs.self_hosted?.log_source || "supervisor.log" }}</code></span>
          <button v-if="isLoopback" type="button" class="btn btn-sm btn-ghost" :disabled="logsLoading" @click="fetchLogs">刷新日志</button>
        </div>
        <pre class="code-box">{{ formatLogText("self_hosted") }}</pre>
      </div>
    </section>
  </div>
</template>
