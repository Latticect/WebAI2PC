<script setup lang="ts">
import { computed, ref } from "vue";
import { apiPost } from "../api/client";
import {
  applyState,
  lockStudio,
  openDashboard,
  openSettings,
  toast,
  useStudioStore,
} from "../stores/studio";

const { store, isLocked, isLoopback, isReadonly } = useStudioStore();
const switching = ref(false);

const statusDotClass = computed(() => {
  const kind = store.state.status_kind || "online";
  if (kind === "error" || kind === "offline") return "status-dot error";
  if (kind === "warn" || kind === "connecting") return "status-dot warn";
  if (isReadonly.value) return "status-dot readonly";
  return "status-dot";
});

async function toggleQuickReadonly(): Promise<void> {
  if (switching.value) return;
  switching.value = true;
  const targetMode = isReadonly.value ? "full_dev" : "readonly";
  try {
    const res = await apiPost("/api/studio/tools-safety", { safety_mode: targetMode });
    if (!res.ok) {
      toast(res.error || "切换安全模式失败", "error");
      return;
    }
    applyState(res);
    toast(
      res.message || (targetMode === "readonly" ? "已切为只读浏览模式" : "已恢复工作区开发模式"),
      "ok",
    );
  } finally {
    switching.value = false;
  }
}
</script>

<template>
  <header class="topbar">
    <div class="topbar-inner">
      <div class="brand">
        <img
          :src="'/static/brand/webai2pc-mark-v2-light.svg'"
          alt="WebAI2PC"
          class="brand-mark"
        />
        <div>
          <div class="brand-title">
            <span>WebAI2PC Studio</span>
            <span class="badge" v-if="store.state.product_version">
              v{{ store.state.product_version }}
            </span>
          </div>
          <div class="brand-sub">
            <span :class="statusDotClass"></span>
            <span>{{ store.state.status_text || "在线运行" }}</span>
            <span v-if="store.state.device_label">· {{ store.state.device_label }}</span>
          </div>
        </div>
      </div>

      <nav v-if="!isLocked" class="topbar-nav" aria-label="主导航">
        <button
          type="button"
          class="nav-tab"
          :class="{ active: store.activeTab === 'dashboard' }"
          @click="openDashboard"
        >
          工作台
        </button>
        <button
          type="button"
          class="nav-tab"
          :class="{ active: store.activeTab === 'settings' }"
          @click="openSettings(store.settingsCategory)"
        >
          设置
        </button>
      </nav>

      <div v-if="!isLocked" class="topbar-actions">
        <button
          type="button"
          class="btn btn-sm"
          :class="isReadonly ? 'btn-primary' : ''"
          :disabled="switching"
          @click="toggleQuickReadonly"
        >
          {{ isReadonly ? "恢复开发" : "一键只读" }}
        </button>
        <button
          v-if="!isLoopback"
          type="button"
          class="btn btn-sm btn-ghost"
          @click="lockStudio"
        >
          锁定
        </button>
      </div>
    </div>
  </header>
</template>
