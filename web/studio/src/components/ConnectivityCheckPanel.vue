<script setup lang="ts">
import { computed } from "vue";
import { copyToClipboard } from "../api/client";
import { toast } from "../stores/studio";
import type {
  ConnCheckGatewayItem,
  ConnCheckStatus,
  ConnectivityCheckResult,
} from "../types/studio";

const props = defineProps<{
  result: ConnectivityCheckResult;
  loading?: boolean;
}>();

const emit = defineEmits<{
  recheck: [];
  close: [];
}>();

const GW_LABELS: Record<string, string> = {
  openssh: "OpenSSH 穿透",
  cf_quick: "Cloudflare 临时穿透",
  cf_workers: "Cloudflare 固定网关",
  cf_tunnel: "Cloudflare 域名 Tunnel",
  instant: "OpenSSH 穿透",
  workers_dev: "Cloudflare 固定网关",
  self_hosted: "自有服务",
};

const overallStatus = computed<ConnCheckStatus>(() => {
  if (props.result.overall_status) return props.result.overall_status;
  return props.result.ok === false ? "error" : "ok";
});

const overallTone = computed<"ok" | "warn" | "error">(() => {
  if (overallStatus.value === "error") return "error";
  if (overallStatus.value === "warn" || overallStatus.value === "connecting") return "warn";
  return "ok";
});

const overallLabel = computed(() => {
  if (overallTone.value === "error") return "检测到异常";
  if (overallTone.value === "warn") return "存在提醒";
  return "全部畅通";
});

const checkedTimeText = computed(() => {
  const ts = props.result.checked_at;
  if (!ts) return "";
  const d = new Date(ts * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
});

function statusBadgeClass(st?: ConnCheckStatus): string {
  if (st === "ok") return "badge-ok";
  if (st === "error") return "badge-danger";
  if (st === "warn" || st === "connecting") return "badge-warn";
  return "";
}

function stepNumClass(st?: ConnCheckStatus): string {
  if (st === "ok") return "ok";
  if (st === "error") return "error";
  if (st === "warn" || st === "connecting") return "warn";
  return "";
}

function statusText(st?: ConnCheckStatus, isGateway = false): string {
  if (st === "ok") return isGateway ? "已连通" : "正常";
  if (st === "error") return "异常";
  if (st === "warn") return "提醒";
  if (st === "connecting") return "连接中";
  if (st === "disabled") return "未开启";
  if (st === "skipped") return "已跳过";
  return st || "未知";
}

function gwLabel(g: ConnCheckGatewayItem): string {
  return GW_LABELS[g.gateway_id] || g.label_zh || g.gateway_id;
}

const gatewayAggStatus = computed<ConnCheckStatus>(() => {
  const items = props.result.gateways || [];
  if (!items.length) return "disabled";
  if (items.some((g) => g.status === "error")) return "error";
  if (items.some((g) => g.status === "connecting")) return "connecting";
  if (items.some((g) => g.status === "warn")) return "warn";
  if (items.some((g) => g.status === "ok")) return "ok";
  return "disabled";
});

const gatewaySingleLatency = computed<number | null>(() => {
  const active = (props.result.gateways || []).filter((g) => g.enabled && g.latency_ms != null);
  if (active.length === 1 && active[0].latency_ms != null) return active[0].latency_ms;
  return null;
});

const activeProtoItems = computed(() =>
  (props.result.mcp_protocol?.items || []).filter((p) => p.status !== "skipped"),
);

async function copyShareText(): Promise<void> {
  const text = props.result.redacted_share_text || "";
  if (!text) return;
  const ok = await copyToClipboard(text);
  toast(ok ? "已复制脱敏诊断摘要" : "复制失败，请手动展开复制", ok ? "ok" : "error");
}
</script>

<template>
  <div class="diag-panel stack-sm">
    <!-- Summary Banner -->
    <div class="diag-banner" :class="overallTone">
      <div class="diag-banner-main">
        <span class="badge" :class="statusBadgeClass(overallTone)">{{ overallLabel }}</span>
        <span class="diag-banner-text">{{ result.summary_zh || result.summary || "诊断完成" }}</span>
      </div>
      <div class="row">
        <span v-if="result.duration_ms != null" class="diag-chip mono">总耗时 {{ result.duration_ms }}ms</span>
        <span v-if="checkedTimeText" class="diag-chip mono">{{ checkedTimeText }}</span>
        <button type="button" class="btn btn-sm" :disabled="loading" @click="emit('recheck')">
          {{ loading ? "检查中…" : "重新检查" }}
        </button>
        <button
          v-if="result.redacted_share_text"
          type="button"
          class="btn btn-sm"
          @click="copyShareText"
        >
          复制脱敏摘要
        </button>
        <button type="button" class="btn btn-sm btn-ghost" @click="emit('close')">收起</button>
      </div>
    </div>

    <!-- 4-Layer Diagnostic Steps -->
    <div class="diag-list">
      <!-- Step 1: Local Service -->
      <div v-if="result.local_service" class="diag-step">
        <div class="diag-step-head">
          <div class="row">
            <span class="diag-step-num" :class="stepNumClass(result.local_service.status)">1</span>
            <span class="diag-step-title">本机回环服务</span>
            <span class="badge" :class="statusBadgeClass(result.local_service.status)">
              {{ statusText(result.local_service.status) }}
            </span>
          </div>
          <span v-if="result.local_service.latency_ms != null" class="diag-chip mono">
            {{ result.local_service.latency_ms }}ms
          </span>
        </div>
        <div class="diag-step-msg">{{ result.local_service.message_zh }}</div>
        <div class="diag-chips">
          <span v-if="result.local_service.port" class="diag-chip mono">
            127.0.0.1:{{ result.local_service.port }}
          </span>
          <span v-if="result.local_service.version" class="diag-chip mono">
            v{{ result.local_service.version }}
          </span>
          <span v-if="result.local_service.tool_count != null" class="diag-chip">
            {{ result.local_service.tool_count }} 个工具
          </span>
          <span
            class="diag-chip"
            :class="result.local_service.no_proxy_ok ? 'ok' : 'warn'"
          >
            NO_PROXY {{ result.local_service.no_proxy_ok ? "正常" : "缺少回环" }}
          </span>
        </div>
      </div>

      <!-- Step 2: Proxy & Dependencies -->
      <div v-if="result.proxy_and_deps" class="diag-step">
        <div class="diag-step-head">
          <div class="row">
            <span class="diag-step-num" :class="stepNumClass(result.proxy_and_deps.status)">2</span>
            <span class="diag-step-title">代理与依赖组件</span>
            <span class="badge" :class="statusBadgeClass(result.proxy_and_deps.status)">
              {{ statusText(result.proxy_and_deps.status) }}
            </span>
          </div>
          <span
            v-if="result.proxy_and_deps.proxy_configured && result.proxy_and_deps.latency_ms != null"
            class="diag-chip mono"
          >
            {{ result.proxy_and_deps.latency_ms }}ms
          </span>
        </div>
        <div class="diag-step-msg">{{ result.proxy_and_deps.message_zh }}</div>
        <div class="diag-chips">
          <span
            v-if="result.proxy_and_deps.proxy_configured"
            class="diag-chip mono"
            :class="result.proxy_and_deps.proxy_reachable ? 'ok' : 'danger'"
          >
            代理 {{ result.proxy_and_deps.proxy_endpoint }}（{{
              result.proxy_and_deps.proxy_reachable ? "连通" : "未响应"
            }}）
          </span>
          <span v-else class="diag-chip">直连模式（无系统代理）</span>
          <span
            class="diag-chip"
            :class="result.proxy_and_deps.ssh_available ? 'ok' : ''"
          >
            ssh: {{ result.proxy_and_deps.ssh_available ? "已就绪" : "未安装" }}
          </span>
          <span
            class="diag-chip"
            :class="result.proxy_and_deps.cloudflared_available ? 'ok' : ''"
          >
            cloudflared: {{ result.proxy_and_deps.cloudflared_available ? "已就绪" : "未安装" }}
          </span>
        </div>
      </div>

      <!-- Step 3: Public HTTPS Gateways -->
      <div class="diag-step">
        <div class="diag-step-head">
          <div class="row">
            <span class="diag-step-num" :class="stepNumClass(gatewayAggStatus)">3</span>
            <span class="diag-step-title">公网 HTTPS 网关探测</span>
            <span class="badge" :class="statusBadgeClass(gatewayAggStatus)">
              {{ statusText(gatewayAggStatus, true) }}
            </span>
          </div>
          <span v-if="gatewaySingleLatency != null" class="diag-chip mono">
            {{ gatewaySingleLatency }}ms
          </span>
        </div>

        <div v-if="result.gateways && result.gateways.length" class="stack-sm">
          <div v-for="g in result.gateways" :key="g.gateway_id" class="diag-subcard">
            <div class="row-between">
              <div class="row">
                <strong>{{ gwLabel(g) }}</strong>
                <span v-if="g.submode" class="badge mono">{{ g.submode }}</span>
                <span class="badge" :class="statusBadgeClass(g.status)">
                  {{ statusText(g.status, true) }}
                </span>
              </div>
              <span v-if="g.latency_ms != null" class="diag-chip mono">{{ g.latency_ms }}ms</span>
            </div>
            <div v-if="g.masked_url" class="diag-url mono">{{ g.masked_url }}</div>
            <div class="diag-step-msg">{{ g.message_zh }}</div>
            <div
              v-if="g.direct?.attempted || g.via_proxy?.attempted"
              class="diag-chips"
            >
              <span
                v-if="g.direct?.attempted"
                class="diag-chip mono"
                :class="g.direct.ok ? 'ok' : 'danger'"
              >
                直连: {{ g.direct.ok ? "正常" : "失败" }} (HTTP {{ g.direct.http_status || "-" }} ·
                {{ g.direct.latency_ms ?? "-" }}ms)
              </span>
              <span
                v-if="g.via_proxy?.attempted"
                class="diag-chip mono"
                :class="g.via_proxy.ok ? 'ok' : 'danger'"
              >
                经代理: {{ g.via_proxy.ok ? "正常" : "失败" }} (HTTP
                {{ g.via_proxy.http_status || "-" }} · {{ g.via_proxy.latency_ms ?? "-" }}ms)
              </span>
            </div>
          </div>
        </div>
        <div v-else class="diag-step-msg">暂无可探测的网关通道。</div>
      </div>

      <!-- Step 4: OAuth & MCP Handshake -->
      <div v-if="result.mcp_protocol" class="diag-step">
        <div class="diag-step-head">
          <div class="row">
            <span class="diag-step-num" :class="stepNumClass(result.mcp_protocol.status)">4</span>
            <span class="diag-step-title">OAuth 与 MCP 协议握手</span>
            <span class="badge" :class="statusBadgeClass(result.mcp_protocol.status)">
              {{ statusText(result.mcp_protocol.status) }}
            </span>
          </div>
        </div>
        <div class="diag-step-msg">{{ result.mcp_protocol.message_zh }}</div>
        <div v-if="activeProtoItems.length" class="stack-sm">
          <div v-for="p in activeProtoItems" :key="p.gateway_id" class="diag-chips">
            <span
              class="diag-chip mono"
              :class="p.oauth_metadata_ok ? 'ok' : 'danger'"
            >
              OAuth 元数据: {{ p.oauth_metadata_ok ? "正常" : "异常" }} (HTTP
              {{ p.oauth_http_status || "-" }} · {{ p.oauth_latency_ms ?? "-" }}ms)
            </span>
            <span
              class="diag-chip mono"
              :class="p.mcp_auth_gate_ok ? 'ok' : 'danger'"
            >
              /mcp 鉴权门禁: {{ p.mcp_auth_gate_ok ? "正常" : "异常" }} (HTTP
              {{ p.mcp_http_status || "-" }} · {{ p.mcp_latency_ms ?? "-" }}ms)
            </span>
          </div>
        </div>
      </div>
    </div>

    <details v-if="result.redacted_share_text" class="advanced" style="margin-top: 0;">
      <summary>查看脱敏诊断文本</summary>
      <div class="advanced-body">
        <pre class="code-box">{{ result.redacted_share_text }}</pre>
      </div>
    </details>
  </div>
</template>
