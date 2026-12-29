<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { apiGet, apiPost } from "../../api/client";
import { applyState, toast, useStudioStore } from "../../stores/studio";
import type { MindboardPolicy, SkillItem } from "../../types/studio";

defineProps<{ expandAdvanced?: boolean }>();
const { store } = useStudioStore();

const tc = computed(() => store.state.tools_center || {});
const mb = computed<Partial<MindboardPolicy>>(() => store.state.mindboard_policy || {});

const skillQuery = ref("");
const localSkills = ref<SkillItem[]>([]);
const marketQuery = ref("");
const marketResults = ref<SkillItem[]>([]);
const trashSkills = ref<SkillItem[]>([]);
const skillDetailText = ref("");
const skillDetailName = ref("");
const annotateTarget = ref("");
const annotateContent = ref("");

async function setRulesMode(mode: "hint" | "auto" | "off"): Promise<void> {
  const res = await apiPost("/api/studio/tools-safety", { project_rules_mode: mode });
  if (!res.ok) return toast(res.error || "更新规范模式失败", "error");
  applyState(res);
  toast(res.message || "已更新项目规范模式", "ok");
}

async function resetRulesCache(): Promise<void> {
  const res = await apiPost("/api/studio/project_rules/reset", { session_key: "all" });
  if (!res.ok) return toast(res.error || "重置规范缓存失败", "error");
  applyState(res);
  toast(res.message || "已重置项目规范缓存", "ok");
}

async function patchMindboard(patch: Record<string, unknown>): Promise<void> {
  const res = await apiPost("/api/studio/mindboard/policy", patch);
  if (!res.ok) return toast(res.error || "更新思考工作台策略失败", "error");
  applyState(res);
  toast(res.message || "已更新思考工作台策略", "ok");
}

async function sendAnnotation(): Promise<void> {
  if (!annotateTarget.value.trim() || !annotateContent.value.trim()) {
    return toast("请填写目标会话 ID 与批注内容", "error");
  }
  const res = await apiPost("/api/studio/mindboard/annotate", {
    target_id: annotateTarget.value.trim(),
    content: annotateContent.value.trim(),
  });
  if (!res.ok) return toast(res.error || "发送批注失败", "error");
  annotateContent.value = "";
  toast(res.message || "已发送人工批注", "ok");
}

async function toggleScanHostSkills(enabled: boolean): Promise<void> {
  const res = await apiPost("/api/studio/tools-safety", {
    scan_host_global_skills: enabled,
  });
  if (!res.ok) return toast(res.error || "更新全局技能扫描失败", "error");
  applyState(res);
  await loadSkills();
}

async function loadSkills(): Promise<void> {
  const q = skillQuery.value.trim() ? `?q=${encodeURIComponent(skillQuery.value.trim())}` : "";
  const res = await apiGet<{ items?: SkillItem[] }>(`/api/studio/skills/local${q}`);
  if (res.ok) localSkills.value = res.items || [];
}

async function loadTrashSkills(): Promise<void> {
  const res = await apiGet<{ items?: SkillItem[] }>("/api/studio/skills/trash");
  if (res.ok) trashSkills.value = res.items || [];
}

async function viewSkillDetail(name: string): Promise<void> {
  const res = await apiGet<{ content?: string }>(`/api/studio/skills/detail?skill=${encodeURIComponent(name)}`);
  if (!res.ok) return toast(res.error || "读取技能详情失败", "error");
  skillDetailName.value = name;
  skillDetailText.value = String(res.content || JSON.stringify(res, null, 2));
}

async function toggleSkill(sk: SkillItem): Promise<void> {
  const res = await apiPost("/api/studio/skills/toggle", {
    skill: sk.name,
    scope: sk.source_scope,
    enabled: !sk.enabled,
  });
  if (!res.ok) return toast(res.error || "切换技能状态失败", "error");
  toast(res.message || "已更新技能状态", "ok");
  await loadSkills();
}

async function trashSkill(sk: SkillItem): Promise<void> {
  const res = await apiPost("/api/studio/skills/trash", {
    skill: sk.name,
    scope: sk.source_scope,
  });
  if (!res.ok) return toast(res.error || "移入回收箱失败", "error");
  toast(res.message || "已移入技能回收箱", "ok");
  await Promise.all([loadSkills(), loadTrashSkills()]);
}

async function restoreSkill(trashId: string): Promise<void> {
  const res = await apiPost("/api/studio/skills/restore", { trash_id: trashId });
  if (!res.ok) return toast(res.error || "恢复技能失败", "error");
  toast(res.message || "已恢复技能", "ok");
  await Promise.all([loadSkills(), loadTrashSkills()]);
}

async function searchMarket(): Promise<void> {
  if (!marketQuery.value.trim()) return;
  const res = await apiGet<{ items?: SkillItem[]; results?: SkillItem[] }>(
    `/api/studio/skills/market?q=${encodeURIComponent(marketQuery.value.trim())}`,
  );
  if (!res.ok) return toast(res.error || "搜索技能市场失败", "error");
  marketResults.value = res.items || res.results || [];
}

onMounted(() => {
  localSkills.value = store.skillsState.items || [];
  void loadSkills();
  void loadTrashSkills();
});
</script>

<template>
  <div class="stack">
    <!-- Project Rules -->
    <section class="card stack-sm">
      <div class="row-between">
        <div>
          <h3 class="card-title">项目规范传递（AGENTS.md / CLAUDE.md）</h3>
          <p class="card-desc">控制 AI 首次进入含规范文件的项目目录时的提醒策略。</p>
        </div>
        <button type="button" class="btn btn-sm" @click="resetRulesCache">重置已注入记录</button>
      </div>
      <div class="row">
        <button
          type="button"
          class="pill-btn"
          :class="{ active: (tc.project_rules_mode || 'hint') === 'hint' }"
          @click="setRulesMode('hint')"
        >
          轻量提醒（推荐）
        </button>
        <button
          type="button"
          class="pill-btn"
          :class="{ active: tc.project_rules_mode === 'auto' }"
          @click="setRulesMode('auto')"
        >
          首触自动附带全文
        </button>
        <button
          type="button"
          class="pill-btn"
          :class="{ active: tc.project_rules_mode === 'off' }"
          @click="setRulesMode('off')"
        >
          关闭
        </button>
      </div>
    </section>

    <!-- Mindboard -->
    <section class="card stack-sm">
      <div>
        <h3 class="card-title">思考工作台与跨会话协同（Mindboard）</h3>
        <p class="card-desc">开启后暴露 think / blackboard 协作工具。</p>
      </div>
      <div class="row">
        <button type="button" class="pill-btn" :class="{ active: (mb.mode || 'solo') === 'off' }" @click="patchMindboard({ mode: 'off' })">
          关闭
        </button>
        <button type="button" class="pill-btn" :class="{ active: (mb.mode || 'solo') === 'solo' }" @click="patchMindboard({ mode: 'solo' })">
          单会话思考（solo）
        </button>
        <button type="button" class="pill-btn" :class="{ active: mb.mode === 'collab' }" @click="patchMindboard({ mode: 'collab' })">
          多会话协同（collab）
        </button>
      </div>

      <details class="advanced" :open="expandAdvanced">
        <summary>高级策略与人工批注</summary>
        <div class="advanced-body stack-sm">
          <div class="grid-2">
            <div>
              <label class="field-label">会话 ID 策略</label>
              <select
                class="select"
                style="width: 100%;"
                :value="mb.session_id_policy || 'auto'"
                @change="patchMindboard({ session_id_policy: ($event.target as HTMLSelectElement).value })"
              >
                <option value="auto">自动（auto）</option>
                <option value="nudge">轻提醒（nudge）</option>
                <option value="required_fast">强制快速（required_fast）</option>
                <option value="strict">严格握手（strict）</option>
              </select>
            </div>
            <div>
              <label class="field-label">顺路消息模式</label>
              <select
                class="select"
                style="width: 100%;"
                :value="mb.piggyback_mode || 'all_tools'"
                @change="patchMindboard({ piggyback_mode: ($event.target as HTMLSelectElement).value })"
              >
                <option value="all_tools">所有工具（all_tools）</option>
                <option value="mindboard_only">仅工作台（mindboard_only）</option>
                <option value="off">关闭（off）</option>
              </select>
            </div>
          </div>
          <div class="row">
            <input v-model="annotateTarget" type="text" class="input" style="flex: 1 1 160px;" placeholder="目标会话 ID" />
            <input v-model="annotateContent" type="text" class="input" style="flex: 2 1 220px;" placeholder="人工批注内容" />
            <button type="button" class="btn btn-sm btn-primary" @click="sendAnnotation">发送批注</button>
          </div>
        </div>
      </details>
    </section>

    <!-- Skills -->
    <section class="card stack-sm">
      <div class="row-between">
        <div>
          <h3 class="card-title">技能库（Skills）</h3>
          <p class="card-desc">管理本地工作区与受管技能目录。</p>
        </div>
        <label class="row" style="font-size: 12.5px; cursor: pointer;">
          <span>扫描本机全局技能（.claude/.codex）</span>
          <input
            type="checkbox"
            class="switch"
            :checked="Boolean(tc.scan_host_global_skills)"
            @change="toggleScanHostSkills(($event.target as HTMLInputElement).checked)"
          />
        </label>
      </div>
      <div class="row">
        <input v-model="skillQuery" type="search" class="input flex-1" placeholder="筛选本地技能…" @keydown.enter.prevent="loadSkills" />
        <button type="button" class="btn btn-sm" @click="loadSkills">筛选</button>
      </div>
      <ul class="list" style="max-height: 260px; overflow: auto;">
        <li v-if="!localSkills.length" class="list-empty">暂无已发现技能</li>
        <li v-for="sk in localSkills" :key="`${sk.source_scope}:${sk.name}`" class="list-item">
          <div style="min-width: 0; flex: 1;">
            <div class="row">
              <strong>{{ sk.name }}</strong>
              <span class="badge">{{ sk.scope_label || sk.source_scope }}</span>
              <span class="badge" :class="sk.enabled !== false ? 'badge-ok' : ''">
                {{ sk.enabled !== false ? "启用" : "停用" }}
              </span>
            </div>
            <div v-if="sk.description" style="font-size: 12px; color: var(--ink-muted);">{{ sk.description }}</div>
          </div>
          <div class="row">
            <button type="button" class="btn btn-sm btn-ghost" @click="viewSkillDetail(sk.name)">查看</button>
            <button type="button" class="btn btn-sm" @click="toggleSkill(sk)">
              {{ sk.enabled !== false ? "停用" : "启用" }}
            </button>
            <button type="button" class="btn btn-sm btn-ghost" @click="trashSkill(sk)">删除</button>
          </div>
        </li>
      </ul>
      <div v-if="skillDetailText" class="stack-sm">
        <div class="row-between">
          <span class="field-label" style="margin: 0;">技能详情：<code>{{ skillDetailName }}</code></span>
          <button type="button" class="btn btn-sm btn-ghost" @click="skillDetailText = ''">收起</button>
        </div>
        <pre class="code-box">{{ skillDetailText }}</pre>
      </div>

      <details class="advanced" :open="expandAdvanced">
        <summary>高级选项：技能市场搜索与回收箱（{{ trashSkills.length }}）</summary>
        <div class="advanced-body stack">
          <div class="row">
            <input v-model="marketQuery" type="search" class="input flex-1" placeholder="搜索线上技能市场…" @keydown.enter.prevent="searchMarket" />
            <button type="button" class="btn btn-sm" @click="searchMarket">搜索</button>
          </div>
          <ul v-if="marketResults.length" class="list">
            <li v-for="m in marketResults" :key="m.name + (m.install_ref || '')" class="list-item">
              <div style="flex: 1; min-width: 0;">
                <strong>{{ m.name }}</strong>
                <div style="font-size: 12px; color: var(--ink-muted);">{{ m.description }}</div>
              </div>
              <span v-if="m.install_ref" class="badge">{{ m.install_ref }}</span>
            </li>
          </ul>
          <div v-if="trashSkills.length" class="stack-sm">
            <div class="field-label" style="margin: 0;">技能回收箱</div>
            <ul class="list">
              <li v-for="t in trashSkills" :key="t.trash_id || t.name" class="list-item">
                <span>{{ t.name }}</span>
                <button type="button" class="btn btn-sm" @click="restoreSkill(t.trash_id || 'latest')">恢复</button>
              </li>
            </ul>
          </div>
        </div>
      </details>
    </section>
  </div>
</template>
