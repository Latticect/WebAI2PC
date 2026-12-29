<script setup lang="ts">
import { computed, ref } from "vue";
import { apiPost, apiUpload, copyToClipboard } from "../../api/client";
import { applyState, toast, useStudioStore } from "../../stores/studio";

defineProps<{ expandAdvanced?: boolean }>();
const { store, isLoopback, activeGatewayId } = useStudioStore();

const patLabel = ref("");
const patReadonly = ref(false);
const patTtlDays = ref(30);
const mintedToken = ref("");
const chatgptScope = ref<"full" | "readonly">("full");
const chatgptPrompt = ref("");
const loadingChatgpt = ref(false);
const revealedPw = ref("");
const exportPass = ref("");
const importPass = ref("");
const importFile = ref<File | null>(null);

const sessions = computed(() => store.state.authorized_sessions || store.state.connection?.authorized_sessions || []);
const conn = computed(() => store.state.connection || {});

async function revokeClient(clientId: string): Promise<void> {
  const res = await apiPost("/api/studio/connection", {
    action: "revoke_client",
    client_id: clientId,
  });
  if (!res.ok) return toast(res.error || "断开会话失败", "error");
  applyState(res);
  toast(res.message || "已断开该会话", "ok");
}

async function revokeAll(): Promise<void> {
  const res = await apiPost("/api/studio/connection", { action: "revoke_sessions" });
  if (!res.ok) return toast(res.error || "断开全部失败", "error");
  applyState(res);
  toast(res.message || "已断开全部会话", "ok");
}

async function mintPat(): Promise<void> {
  const res = await apiPost<{ minted_token?: { token?: string } }>("/api/studio/tokens/mint", {
    label: patLabel.value.trim(),
    readonly: patReadonly.value,
    ttl_days: Number(patTtlDays.value) || 30,
  });
  if (!res.ok) return toast(res.error || "签发专用密钥失败", "error");
  applyState(res);
  mintedToken.value = res.minted_token?.token || "";
  patLabel.value = "";
  toast(res.message || "已签发专用密钥（仅本次显示明文）", "ok");
}

async function copySecret(text: string): Promise<void> {
  const ok = await copyToClipboard(text);
  toast(ok ? "已复制" : "复制失败", ok ? "ok" : "error");
}

async function buildChatgptPrompt(): Promise<void> {
  loadingChatgpt.value = true;
  try {
    const res = await apiPost<{ prompt?: string }>("/api/studio/chatgpt-oneclick", {
      scope: chatgptScope.value,
      lang: "zh",
      gateway_id: activeGatewayId.value,
    });
    if (!res.ok) {
      toast(res.error || "生成提示词失败（请先确保有可用的 HTTPS 网关）", "error");
      return;
    }
    chatgptPrompt.value = res.prompt || "";
    if (chatgptPrompt.value) {
      await copyToClipboard(chatgptPrompt.value);
      toast("已生成并复制 ChatGPT 一键配置提示词", "ok");
    }
  } finally {
    loadingChatgpt.value = false;
  }
}

async function revealBackupPassword(): Promise<void> {
  const res = await apiPost<{ connection_password?: string }>("/api/studio/connection", {
    action: "reveal_password",
  });
  if (!res.ok) return toast(res.error || "读取备用口令失败", "error");
  revealedPw.value = res.connection_password || "";
}

async function rotateBackupPassword(): Promise<void> {
  const res = await apiPost<{ connection_password?: string }>("/api/studio/connection", {
    action: "rotate_password",
  });
  if (!res.ok) return toast(res.error || "重置备用口令失败", "error");
  applyState(res);
  revealedPw.value = res.connection_password || "";
  toast(res.message || "已重置 20 位备用口令", "ok");
}

async function wipePlaintextPw(): Promise<void> {
  const res = await apiPost("/api/studio/connection", {
    action: "wipe_plaintext_password",
  });
  if (!res.ok) return toast(res.error || "擦除失败", "error");
  applyState(res);
  toast(res.message || "已擦除本地 txt 明文口令", "ok");
}

async function rotateEndpointSecret(): Promise<void> {
  const res = await apiPost("/api/studio/connection", { action: "rotate_endpoint_secret" });
  if (!res.ok) return toast(res.error || "更新保护路径失败", "error");
  applyState(res);
  toast(res.message || "已更新 /c/ 保护路径", "ok");
}

async function disableEndpointSecret(): Promise<void> {
  const res = await apiPost("/api/studio/connection", { action: "disable_endpoint_secret" });
  if (!res.ok) return toast(res.error || "关闭保护路径失败", "error");
  applyState(res);
  toast(res.message || "已恢复默认 /mcp 路径", "ok");
}

async function exportIdentityPng(): Promise<void> {
  if (!exportPass.value) return toast("请输入加密口令", "error");
  const res = await apiPost<{ png_base64?: string; filename?: string }>(
    "/api/studio/identity/export_png",
    { passphrase: exportPass.value },
  );
  if (!res.ok || !res.png_base64) return toast(res.error || "导出恢复卡失败", "error");
  const a = document.createElement("a");
  a.href = `data:image/png;base64,${res.png_base64}`;
  a.download = res.filename || "cosmos-identity.png";
  a.click();
  exportPass.value = "";
  toast("已导出加密身份恢复卡 PNG", "ok");
}

async function importIdentityPng(): Promise<void> {
  if (!importFile.value || !importPass.value) return toast("请选择恢复卡 PNG 并输入口令", "error");
  const fd = new FormData();
  fd.append("file", importFile.value);
  fd.append("passphrase", importPass.value);
  const res = await apiUpload("/api/studio/identity/import_png", fd);
  if (!res.ok) return toast(res.error || "导入恢复卡失败", "error");
  importFile.value = null;
  importPass.value = "";
  applyState(res);
  toast(res.message || "已恢复身份配置", "ok");
}
</script>

<template>
  <div class="stack">
    <!-- Authorized Sessions -->
    <section class="card stack-sm">
      <div class="row-between">
        <div>
          <h3 class="card-title">已授权会话（{{ sessions.length }}）</h3>
          <p class="card-desc">吊销后对应网页端连接或密钥立即失效。</p>
        </div>
        <button type="button" class="btn btn-sm btn-danger" :disabled="!sessions.length" @click="revokeAll">
          全部断开
        </button>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>客户端</th>
              <th>类型</th>
              <th>权限</th>
              <th>过期时间</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!sessions.length">
              <td colspan="5" class="list-empty">暂无已授权会话</td>
            </tr>
            <tr v-for="s in sessions" :key="s.client_id">
              <td>{{ s.client_name || s.client_id }}</td>
              <td><span class="badge">{{ s.token_kind || s.platform || "oauth" }}</span></td>
              <td>
                <span class="badge" :class="s.readonly ? 'badge-warn' : 'badge-ok'">
                  {{ s.scope_label || (s.readonly ? "只读" : "读写") }}
                </span>
              </td>
              <td>{{ s.expires_at_text || "-" }}</td>
              <td style="text-align: right;">
                <button type="button" class="btn btn-sm btn-ghost" @click="revokeClient(s.client_id)">断开</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- PAT Minting -->
    <section v-if="isLoopback" class="card stack-sm">
      <div>
        <h3 class="card-title">签发专用密钥（PAT）</h3>
        <p class="card-desc">用于受限工作区 ChatGPT Sites 私有桥接或无浏览器 CLI（仅本机回环可用）。</p>
      </div>
      <div class="row">
        <input v-model="patLabel" type="text" class="input flex-1" maxlength="60" placeholder="备注名称（选填）" />
        <select v-model="patReadonly" class="select">
          <option :value="false">读写</option>
          <option :value="true">仅只读</option>
        </select>
        <input v-model.number="patTtlDays" type="number" class="input" style="width: 90px;" min="1" max="365" />
        <button type="button" class="btn btn-primary btn-sm" @click="mintPat">生成密钥</button>
      </div>
      <div v-if="mintedToken" class="callout callout-warn stack-sm">
        <div><strong>仅本次显示明文，请妥善保存：</strong></div>
        <div class="url-box">
          <span class="url-text">{{ mintedToken }}</span>
          <button type="button" class="btn btn-sm" @click="copySecret(mintedToken)">复制</button>
          <button type="button" class="btn btn-sm btn-ghost" @click="mintedToken = ''">关闭</button>
        </div>
      </div>
    </section>

    <!-- ChatGPT One-Click Prompt -->
    <section v-if="isLoopback" class="card stack-sm">
      <div>
        <h3 class="card-title">ChatGPT 受限工作区一键提示词</h3>
        <p class="card-desc">
          当 ChatGPT 工作区禁止外部自定义 MCP（返回 403）时，生成发给 Work 的私有桥接部署提示词；会自动签发专用密钥（仅本机回环可用）。
        </p>
      </div>
      <div class="row">
        <select v-model="chatgptScope" class="select">
          <option value="full">读写（默认）</option>
          <option value="readonly">仅只读</option>
        </select>
        <button
          type="button"
          class="btn btn-primary btn-sm"
          :disabled="loadingChatgpt"
          @click="buildChatgptPrompt"
        >
          {{ loadingChatgpt ? "生成中…" : "生成并复制提示词" }}
        </button>
      </div>
      <div v-if="chatgptPrompt" class="stack-sm">
        <div class="row-between">
          <span class="badge badge-warn">含明文专用密钥，仅粘贴给 ChatGPT Work</span>
          <div class="row">
            <button type="button" class="btn btn-sm" @click="copySecret(chatgptPrompt)">再次复制</button>
            <button type="button" class="btn btn-sm btn-ghost" @click="chatgptPrompt = ''">收起</button>
          </div>
        </div>
        <pre class="code-box">{{ chatgptPrompt }}</pre>
      </div>
    </section>

    <!-- Advanced credentials -->
    <details class="card advanced" style="margin-top: 0;" :open="expandAdvanced">
      <summary>高级凭据：20 位备用口令、路径保护与身份恢复卡</summary>
      <div class="advanced-body stack">
        <div v-if="isLoopback" class="stack-sm">
          <div class="field-label" style="margin: 0;">20 位固定备用口令</div>
          <div class="row">
            <code class="badge">{{ revealedPw || conn.connection_password_masked || "已保存" }}</code>
            <button type="button" class="btn btn-sm" @click="revealBackupPassword">显示明文</button>
            <button v-if="revealedPw" type="button" class="btn btn-sm" @click="copySecret(revealedPw)">复制</button>
            <button type="button" class="btn btn-sm" @click="rotateBackupPassword">重置口令</button>
            <button type="button" class="btn btn-sm btn-ghost" @click="wipePlaintextPw">擦除 txt 明文</button>
          </div>
        </div>

        <div class="stack-sm">
          <div class="field-label" style="margin: 0;">URL 路径保护（/c/ 随机后缀）</div>
          <div class="row">
            <span class="badge" :class="conn.endpoint_secret_enabled ? 'badge-ok' : ''">
              {{ conn.endpoint_secret_enabled ? `已开启（${conn.endpoint_secret_masked || "隐藏"}）` : "未开启（默认 /mcp）" }}
            </span>
            <button type="button" class="btn btn-sm" @click="rotateEndpointSecret">开启 / 更换路径</button>
            <button v-if="conn.endpoint_secret_enabled" type="button" class="btn btn-sm btn-ghost" @click="disableEndpointSecret">
              关闭并恢复 /mcp
            </button>
          </div>
        </div>

        <div class="stack-sm">
          <div class="field-label" style="margin: 0;">加密身份恢复卡（PNG）</div>
          <div class="row">
            <input v-model="exportPass" type="password" class="input flex-1" placeholder="导出加密口令" autocomplete="off" />
            <button type="button" class="btn btn-sm" @click="exportIdentityPng">导出 PNG</button>
          </div>
          <div class="row">
            <input
              type="file"
              accept="image/png"
              class="input"
              @change="importFile = (($event.target as HTMLInputElement).files || [])[0] || null"
            />
            <input v-model="importPass" type="password" class="input flex-1" placeholder="导入解密口令" autocomplete="off" />
            <button type="button" class="btn btn-sm" @click="importIdentityPng">导入恢复</button>
          </div>
        </div>
      </div>
    </details>
  </div>
</template>
