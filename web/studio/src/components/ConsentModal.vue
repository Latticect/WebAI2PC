<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { apiPost } from "../api/client";
import { toast, useStudioStore } from "../stores/studio";
import type { PendingConsent } from "../types/studio";

const { store } = useStudioStore();
const dismissedRefs = ref<Record<string, boolean>>({});
const grantScope = ref<"default" | "readonly">("default");
const sessionTtl = ref<"30d" | "2h">("30d");
const busy = ref(false);

const activeConsent = computed<PendingConsent | null>(() => {
  return (
    store.pendingConsents.find((c) => !dismissedRefs.value[c.ticket_ref]) || null
  );
});

watch(activeConsent, (item) => {
  if (!item) return;
  grantScope.value = item.is_readonly_resource ? "readonly" : "default";
  sessionTtl.value = item.selected_ttl === "2h" ? "2h" : "30d";
});

async function decide(decision: "allow" | "deny"): Promise<void> {
  const item = activeConsent.value;
  if (!item || busy.value) return;
  busy.value = true;
  try {
    const res = await apiPost<{ pending_consents?: PendingConsent[] }>(
      "/api/studio/consent/decision",
      {
        ticket_ref: item.ticket_ref,
        decision,
        grant_scope: grantScope.value,
        session_ttl: sessionTtl.value,
      },
    );
    dismissedRefs.value[item.ticket_ref] = true;
    if (Array.isArray(res.pending_consents)) {
      store.pendingConsents = res.pending_consents;
    } else {
      store.pendingConsents = store.pendingConsents.filter(
        (c) => c.ticket_ref !== item.ticket_ref,
      );
    }
    if (res.ok) {
      toast(res.message || (decision === "allow" ? "已允许连接" : "已拒绝连接"), "ok");
    } else {
      toast(res.error || "处理授权请求失败", "error");
    }
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div v-if="activeConsent" class="modal-backdrop">
    <div class="modal-card stack">
      <div>
        <h2 class="card-title" style="font-size: 16px;">新的 OAuth 连接授权请求</h2>
        <p class="card-desc">请核对客户端名称、回调域名与 4 位核对码后决定是否放行。</p>
      </div>
      <div class="callout callout-info stack-sm">
        <div><strong>客户端：</strong>{{ activeConsent.client_name || "未命名客户端" }}</div>
        <div><strong>回调域名：</strong><code>{{ activeConsent.redirect_host || "未知" }}</code></div>
        <div v-if="activeConsent.pair_code">
          <strong>4 位核对码：</strong>
          <code style="font-size: 16px; font-weight: 700;">{{ activeConsent.pair_code }}</code>
        </div>
      </div>
      <div class="grid-2">
        <div>
          <label class="field-label">授权范围</label>
          <select v-model="grantScope" class="select" style="width: 100%;" :disabled="activeConsent.is_readonly_resource">
            <option value="default">跟随当前权限档位（读写）</option>
            <option value="readonly">仅只读访问</option>
          </select>
        </div>
        <div>
          <label class="field-label">会话有效期</label>
          <select v-model="sessionTtl" class="select" style="width: 100%;">
            <option value="30d">长期（30 天）</option>
            <option value="2h">临时（2 小时）</option>
          </select>
        </div>
      </div>
      <div class="row" style="justify-content: flex-end;">
        <button type="button" class="btn btn-danger" :disabled="busy" @click="decide('deny')">
          拒绝
        </button>
        <button type="button" class="btn btn-primary" :disabled="busy" @click="decide('allow')">
          允许连接
        </button>
      </div>
    </div>
  </div>
</template>
