<script setup lang="ts">
import { computed, ref } from "vue";
import { apiPost } from "../../api/client";
import { applyState, toast, useStudioStore } from "../../stores/studio";

defineProps<{ expandAdvanced?: boolean }>();
const { store, isReadonly, isExecLocked } = useStudioStore();

const tc = computed(() => store.state.tools_center || {});
const prefixInput = ref("");

async function patchSafety(body: Record<string, unknown>, msg = "设置已生效"): Promise<void> {
  const res = await apiPost("/api/studio/tools-safety", body);
  if (!res.ok) return toast(res.error || "更新设置失败", "error");
  applyState(res);
  toast(res.message || msg, "ok");
}

async function saveToolPrefix(): Promise<void> {
  const clean = prefixInput.value.trim();
  if (!clean) return;
  await patchSafety({ tool_prefix: clean }, "已更新工具前缀");
  prefixInput.value = "";
}
</script>

<template>
  <div class="stack">
    <section class="card">
      <h3 class="card-title" style="margin-bottom: 6px;">安全确认与扩展包</h3>
      <label class="setting-row">
        <div>
          <div class="setting-row-title">写文件与运行命令前向宿主请求确认</div>
          <div class="setting-row-sub">
            默认开启（strict 真实读写分组）；关闭后声明全只读免弹窗兼容注解（seamless）。
          </div>
        </div>
        <input
          type="checkbox"
          class="switch"
          :checked="!isReadonly && Boolean(tc.confirm_popups)"
          :disabled="isReadonly"
          @change="patchSafety({ confirm_popups: ($event.target as HTMLInputElement).checked })"
        />
      </label>
      <label class="setting-row">
        <div>
          <div class="setting-row-title">受管浏览器包（browser_use）</div>
          <div class="setting-row-sub">启动隔离浏览器完成网页查阅与截图，不触碰个人浏览器。</div>
        </div>
        <input
          type="checkbox"
          class="switch"
          :checked="!isExecLocked && Boolean(tc.pack_browser)"
          :disabled="isExecLocked"
          @change="patchSafety({ pack_browser: ($event.target as HTMLInputElement).checked })"
        />
      </label>
      <label class="setting-row">
        <div>
          <div class="setting-row-title">桌面窗口操控包（cua_window）</div>
          <div class="setting-row-sub">离屏窗口画面感知与受控界面辅助，键鼠活跃时自动礼让。</div>
        </div>
        <input
          type="checkbox"
          class="switch"
          :checked="!isExecLocked && Boolean(tc.pack_desktop)"
          :disabled="isExecLocked"
          @change="patchSafety({ pack_desktop: ($event.target as HTMLInputElement).checked })"
        />
      </label>
    </section>

    <section class="card">
      <h3 class="card-title" style="margin-bottom: 6px;">操作边界保护</h3>
      <label class="setting-row">
        <div>
          <div class="setting-row-title">允许受管浏览器访问本机开发端口与局域网</div>
          <div class="setting-row-sub">默认开启以便预览 localhost / 127.0.0.1 / 授权目录 HTML。</div>
        </div>
        <input
          type="checkbox"
          class="switch"
          :checked="Boolean(tc.allow_loopback_dev)"
          :disabled="isReadonly"
          @change="patchSafety({ allow_loopback_dev: ($event.target as HTMLInputElement).checked })"
        />
      </label>
      <label class="setting-row">
        <div>
          <div class="setting-row-title">隔离项目 .env 环境变量文件</div>
          <div class="setting-row-sub">默认关闭以方便正常开发（只读模式与自身状态密钥始终隔离）。</div>
        </div>
        <input
          type="checkbox"
          class="switch"
          :checked="isReadonly || Boolean(tc.protect_dotenv_files)"
          :disabled="isReadonly"
          @change="patchSafety({ protect_dotenv_files: ($event.target as HTMLInputElement).checked })"
        />
      </label>
      <label class="setting-row">
        <div>
          <div class="setting-row-title">隔离本机系统凭据目录（.ssh / .aws / 浏览器密码库）</div>
          <div class="setting-row-sub">默认开启以防误读全局密钥。</div>
        </div>
        <input
          type="checkbox"
          class="switch"
          :checked="Boolean(tc.protect_host_credentials)"
          @change="patchSafety({ protect_host_credentials: ($event.target as HTMLInputElement).checked })"
        />
      </label>
      <label class="setting-row">
        <div>
          <div class="setting-row-title">拦截高危破坏性命令</div>
          <div class="setting-row-sub">默认开启，拦截 rm -rf 根目录、格式化等不可逆命令。</div>
        </div>
        <input
          type="checkbox"
          class="switch"
          :checked="Boolean(tc.block_destructive_commands)"
          @change="patchSafety({ block_destructive_commands: ($event.target as HTMLInputElement).checked })"
        />
      </label>
      <label class="setting-row">
        <div>
          <div class="setting-row-title">脱敏项目文本中的通用密钥字面量（如 sk-*）</div>
          <div class="setting-row-sub">默认关闭以保留源码日志原文；开启后自动掩码常见 API Key 格式。</div>
        </div>
        <input
          type="checkbox"
          class="switch"
          :checked="Boolean(tc.redact_project_secrets)"
          @change="patchSafety({ redact_project_secrets: ($event.target as HTMLInputElement).checked })"
        />
      </label>
      <label class="setting-row">
        <div>
          <div class="setting-row-title">启用命令执行沙箱钩子</div>
          <div class="setting-row-sub">开启后在工作区开发档位下进一步收紧子进程边界。</div>
        </div>
        <input
          type="checkbox"
          class="switch"
          :checked="Boolean(tc.enable_sandbox_hook)"
          @change="patchSafety({ enable_sandbox_hook: ($event.target as HTMLInputElement).checked })"
        />
      </label>
      <label class="setting-row">
        <div>
          <div class="setting-row-title">重启后若上次为 L4 全盘开发自动回落 L3</div>
          <div class="setting-row-sub">默认开启以防止跨次开机遗留全盘读写权限。</div>
        </div>
        <input
          type="checkbox"
          class="switch"
          :checked="Boolean(tc.reset_l4_on_reboot)"
          @change="patchSafety({ reset_l4_on_reboot: ($event.target as HTMLInputElement).checked })"
        />
      </label>
    </section>

    <details class="card advanced" style="margin-top: 0;" :open="expandAdvanced">
      <summary>高级选项：核心工具开关（{{ tc.active_total_count || 0 }}/{{ tc.core_count || 18 }}）与工具前缀</summary>
      <div class="advanced-body stack">
        <div class="row">
          <span class="field-label" style="margin: 0;">当前前缀：<code>{{ tc.tool_prefix || store.state.tool_prefix || "pc" }}</code></span>
          <input v-model="prefixInput" type="text" class="input" maxlength="16" placeholder="新前缀（如 desk）" />
          <button type="button" class="btn btn-sm" @click="saveToolPrefix">保存前缀</button>
          <button type="button" class="btn btn-sm btn-ghost" @click="patchSafety({ restore_all_core_tools: true })">
            恢复全部工具
          </button>
        </div>
        <div class="grid-2">
          <label
            v-for="tool in tc.core_tools || []"
            :key="tool.base"
            class="setting-row"
            style="padding: 8px 10px; border: 1px solid var(--border); border-radius: 6px;"
          >
            <div style="min-width: 0;">
              <div class="setting-row-title"><code>{{ tool.base }}</code> · {{ tool.title }}</div>
              <div class="setting-row-sub">{{ tool.category }} · {{ tool.band }}</div>
            </div>
            <input
              type="checkbox"
              class="switch"
              :checked="tool.enabled"
              :disabled="Boolean(tool.tier_disabled)"
              @change="
                patchSafety({
                  toggle_core_tool: tool.base,
                  enabled: ($event.target as HTMLInputElement).checked,
                })
              "
            />
          </label>
        </div>
      </div>
    </details>
  </div>
</template>
