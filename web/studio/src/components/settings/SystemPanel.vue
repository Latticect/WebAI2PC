<script setup lang="ts">
import { ref } from "vue";
import { apiPost } from "../../api/client";
import { toast, useStudioStore } from "../../stores/studio";

defineProps<{ expandAdvanced?: boolean }>();
const { store, isLoopback } = useStudioStore();

const updateResult = ref("");
const checkingUpdate = ref(false);
const applyingUpdate = ref(false);
const serviceConfirmAction = ref<"" | "restart" | "stop" | "stop_disable">("");
const uninstallPreview = ref("");
const uninstallConfirmed = ref(false);
const uninstallPurge = ref(true);

async function checkUpdate(): Promise<void> {
  checkingUpdate.value = true;
  try {
    const res = await apiPost("/api/studio/update", { action: "check" });
    updateResult.value = JSON.stringify(res, null, 2);
    toast(res.ok ? res.message || "已完成版本检查" : res.error || "检查更新失败", res.ok ? "ok" : "error");
  } finally {
    checkingUpdate.value = false;
  }
}

async function applyUpdate(): Promise<void> {
  applyingUpdate.value = true;
  try {
    const res = await apiPost("/api/studio/update", {
      action: "apply",
      allow_tunnel_restart: true,
    });
    updateResult.value = JSON.stringify(res, null, 2);
    toast(res.ok ? res.message || "已触发平滑升级" : res.error || "升级失败", res.ok ? "ok" : "error");
  } finally {
    applyingUpdate.value = false;
  }
}

async function runServiceAction(act: "restart" | "stop" | "stop_disable"): Promise<void> {
  if (serviceConfirmAction.value !== act) {
    serviceConfirmAction.value = act;
    return;
  }
  serviceConfirmAction.value = "";
  const res = await apiPost("/api/studio/service-control", {
    action: act === "stop_disable" ? "stop" : act,
    disable_autostart: act === "stop_disable",
  });
  toast(res.ok ? res.message || "已执行服务控制指令" : res.error || "操作失败", res.ok ? "ok" : "error");
}

async function previewUninstall(): Promise<void> {
  const res = await apiPost("/api/studio/uninstall", {
    dry_run: true,
    purge: uninstallPurge.value,
  });
  uninstallPreview.value = JSON.stringify(res, null, 2);
  if (!res.ok) toast(res.error || "预览卸载计划失败", "error");
}

async function executeUninstall(): Promise<void> {
  if (!uninstallConfirmed.value) return;
  const res = await apiPost("/api/studio/uninstall", {
    dry_run: false,
    purge: uninstallPurge.value,
  });
  uninstallPreview.value = JSON.stringify(res, null, 2);
  toast(res.ok ? res.message || "已开始卸载" : res.error || "卸载失败", res.ok ? "ok" : "error");
}
</script>

<template>
  <div class="stack">
    <section class="card stack-sm">
      <div class="row-between">
        <div>
          <h3 class="card-title">版本检查与升级</h3>
          <p class="card-desc">当前版本 v{{ store.state.product_version || "1.4.0" }}</p>
        </div>
        <div class="row">
          <button type="button" class="btn btn-sm" :disabled="checkingUpdate" @click="checkUpdate">
            {{ checkingUpdate ? "检查中…" : "检查更新" }}
          </button>
          <button type="button" class="btn btn-sm btn-primary" :disabled="applyingUpdate" @click="applyUpdate">
            {{ applyingUpdate ? "升级中…" : "一键升级" }}
          </button>
        </div>
      </div>
      <pre v-if="updateResult" class="code-box">{{ updateResult }}</pre>
    </section>

    <section class="card stack-sm">
      <div>
        <h3 class="card-title">服务控制</h3>
        <p class="card-desc">二次点击确认后执行，防止误触断联。</p>
      </div>
      <div class="row">
        <button type="button" class="btn btn-sm" @click="runServiceAction('restart')">
          {{ serviceConfirmAction === "restart" ? "确认重启服务？" : "重启服务" }}
        </button>
        <button type="button" class="btn btn-sm btn-danger" @click="runServiceAction('stop')">
          {{ serviceConfirmAction === "stop" ? "确认停止服务？" : "停止服务" }}
        </button>
        <button type="button" class="btn btn-sm btn-danger" @click="runServiceAction('stop_disable')">
          {{ serviceConfirmAction === "stop_disable" ? "确认停止并取消自启？" : "停止并取消开机自启" }}
        </button>
        <button v-if="serviceConfirmAction" type="button" class="btn btn-sm btn-ghost" @click="serviceConfirmAction = ''">
          取消
        </button>
      </div>
    </section>

    <details v-if="isLoopback" class="card advanced" style="margin-top: 0;" :open="expandAdvanced">
      <summary>危险区域：卸载 WebAI2PC（仅本机回环可用）</summary>
      <div class="advanced-body stack-sm">
        <label class="row" style="font-size: 13px;">
          <input v-model="uninstallPurge" type="checkbox" />
          <span>同时清空本地凭据与状态目录（purge）</span>
        </label>
        <div class="row">
          <button type="button" class="btn btn-sm" @click="previewUninstall">预览卸载清单</button>
        </div>
        <pre v-if="uninstallPreview" class="code-box">{{ uninstallPreview }}</pre>
        <label class="row" style="font-size: 12.5px; color: var(--danger);">
          <input v-model="uninstallConfirmed" type="checkbox" />
          <span>我已知晓卸载不可逆，确认执行</span>
        </label>
        <div>
          <button type="button" class="btn btn-sm btn-danger" :disabled="!uninstallConfirmed" @click="executeUninstall">
            执行卸载
          </button>
        </div>
      </div>
    </details>
  </div>
</template>
