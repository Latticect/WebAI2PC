<script setup lang="ts">
import { computed } from "vue";
import { openSettings, useStudioStore } from "../stores/studio";
import type { SettingsCategory } from "../types/studio";
import GatewaysPanel from "../components/settings/GatewaysPanel.vue";
import AuthPanel from "../components/settings/AuthPanel.vue";
import SecurityPanel from "../components/settings/SecurityPanel.vue";
import RuntimePanel from "../components/settings/RuntimePanel.vue";
import AgentPanel from "../components/settings/AgentPanel.vue";
import SystemPanel from "../components/settings/SystemPanel.vue";

const { store } = useStudioStore();

const CATEGORIES: Array<{ id: SettingsCategory; label: string; keywords: string }> = [
  {
    id: "gateways",
    label: "连接通道",
    keywords: "网关 隧道 openssh srv.us cloudflare trycloudflare workers 域名 token 自有服务 外网地址 调试日志",
  },
  {
    id: "auth",
    label: "授权与凭据",
    keywords: "oauth 会话 断开 吊销 pat 专用密钥 chatgpt 提示词 一键 sites work 桥接 备用口令 密码 路径保护 /c/ 恢复卡 png",
  },
  {
    id: "security",
    label: "安全与工具",
    keywords: "弹窗 兼容模式 注解 readOnlyHint 浏览器 桌面 扩展包 dotenv 凭据 破坏性命令 脱敏 沙箱 L4 工具 前缀",
  },
  {
    id: "runtime",
    label: "环境与运行",
    keywords: "环境变量 custom_env 刷新 宿主机快照 python conda 解释器 开机自启 防休眠 托盘",
  },
  {
    id: "agent",
    label: "AI 协作与技能",
    keywords: "规范 agents.md project_rules 思考工作台 mindboard 协同 批注 技能 skills 市场 回收箱",
  },
  {
    id: "system",
    label: "更新与系统",
    keywords: "版本 升级 更新 重启 停止 服务控制 卸载",
  },
];

const q = computed(() => store.settingsQuery.trim().toLowerCase());

const matchingCategories = computed(() => {
  if (!q.value) {
    return CATEGORIES.filter((c) => c.id === store.settingsCategory);
  }
  return CATEGORIES.filter(
    (c) =>
      c.label.toLowerCase().includes(q.value) ||
      c.keywords.toLowerCase().includes(q.value),
  );
});
</script>

<template>
  <div class="settings-layout">
    <aside class="settings-sidebar" aria-label="设置分类">
      <button
        v-for="cat in CATEGORIES"
        :key="cat.id"
        type="button"
        class="settings-nav-btn"
        :class="{ active: !q && store.settingsCategory === cat.id }"
        @click="store.settingsQuery = ''; openSettings(cat.id)"
      >
        <span>{{ cat.label }}</span>
      </button>
    </aside>

    <section class="stack" style="min-width: 0;">
      <div class="settings-search-bar" style="margin-bottom: 0;">
        <input
          v-model="store.settingsQuery"
          type="search"
          class="input flex-1"
          placeholder="搜索设置项（如：环境变量、弹窗、Cloudflare、技能、升级）…"
        />
        <button
          v-if="store.settingsQuery"
          type="button"
          class="btn btn-sm"
          @click="store.settingsQuery = ''"
        >
          清除
        </button>
      </div>

      <div v-if="!matchingCategories.length" class="card">
        <div class="list-empty">未找到匹配「{{ store.settingsQuery }}」的设置分类。</div>
      </div>

      <template v-for="cat in matchingCategories" :key="cat.id">
        <GatewaysPanel v-if="cat.id === 'gateways'" :expand-advanced="Boolean(q)" />
        <AuthPanel v-else-if="cat.id === 'auth'" :expand-advanced="Boolean(q)" />
        <SecurityPanel v-else-if="cat.id === 'security'" :expand-advanced="Boolean(q)" />
        <RuntimePanel v-else-if="cat.id === 'runtime'" :expand-advanced="Boolean(q)" />
        <AgentPanel v-else-if="cat.id === 'agent'" :expand-advanced="Boolean(q)" />
        <SystemPanel v-else-if="cat.id === 'system'" :expand-advanced="Boolean(q)" />
      </template>
    </section>
  </div>
</template>
