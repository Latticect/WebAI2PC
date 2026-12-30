<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted } from "vue";
import type { SnapshotDiffResult } from "../types/studio";

const props = defineProps<{
  open: boolean;
  loading: boolean;
  diff: SnapshotDiffResult | null;
  targetPath: string;
  fallbackTime?: string;
  undoing?: boolean;
}>();

const emit = defineEmits<{
  (e: "close"): void;
  (e: "undo", path: string): void;
}>();

const fileName = computed(() => {
  if (props.diff?.file_name) return props.diff.file_name;
  const raw = props.diff?.path || props.targetPath || "";
  const parts = raw.split(/[\\/]/);
  return parts[parts.length - 1] || raw || "文件";
});

const displayPath = computed(() => props.diff?.path || props.targetPath || "");

const timeLabel = computed(() => {
  const t = props.diff?.latest_at;
  if (t && t !== "-") return t;
  return props.fallbackTime || "-";
});

const diffLines = computed(() => {
  const text = props.diff?.diff_text || "";
  if (!text) return [];
  return text.split("\n").map((line, idx) => {
    let kind: "hunk" | "add" | "del" | "ctx" = "ctx";
    if (line.startsWith("@@") || line.startsWith("---") || line.startsWith("+++")) {
      kind = "hunk";
    } else if (line.startsWith("+")) {
      kind = "add";
    } else if (line.startsWith("-")) {
      kind = "del";
    }
    return { idx, text: line || " ", kind };
  });
});

function onKeydown(ev: KeyboardEvent): void {
  if (ev.key === "Escape" && props.open) {
    emit("close");
  }
}

onMounted(() => {
  window.addEventListener("keydown", onKeydown);
});

onBeforeUnmount(() => {
  window.removeEventListener("keydown", onKeydown);
});
</script>

<template>
  <div v-if="open" class="modal-backdrop" @click.self="emit('close')">
    <div class="modal-card modal-card-wide stack-sm" role="dialog" aria-modal="true">
      <div class="row-between">
        <h2 class="card-title" style="font-size: 16px;">修改前后对比 · {{ fileName }}</h2>
        <button type="button" class="btn btn-sm btn-ghost" @click="emit('close')">关闭</button>
      </div>

      <div class="diff-meta">
        <div class="row" style="gap: 8px;">
          <span>快照时间：{{ timeLabel }}</span>
          <template v-if="diff && !diff.is_binary">
            <span class="badge badge-ok">+{{ diff.added_lines || 0 }} 行</span>
            <span class="badge badge-danger">-{{ diff.removed_lines || 0 }} 行</span>
          </template>
          <span v-else-if="diff?.is_binary" class="badge badge-warn">二进制文件</span>
        </div>
        <div class="mono" style="font-size: 11.5px; color: var(--ink-muted); word-break: break-all;">
          {{ displayPath }}
        </div>
      </div>

      <div v-if="loading" class="list-empty" style="padding: 36px 12px;">
        正在加载变更差异…
      </div>
      <div v-else-if="diffLines.length" class="diff-viewer">
        <div
          v-for="row in diffLines"
          :key="row.idx"
          class="diff-line"
          :class="row.kind"
        >{{ row.text }}</div>
      </div>
      <div v-else class="list-empty" style="padding: 28px 12px;">
        （无文本差异或为二进制文件）
      </div>

      <div class="row-between" style="padding-top: 4px;">
        <span style="font-size: 12px; color: var(--ink-muted);">
          按 Esc 或点击空白区域可关闭
        </span>
        <div class="row">
          <button
            v-if="displayPath"
            type="button"
            class="btn btn-sm btn-danger"
            :disabled="loading || undoing"
            @click="emit('undo', displayPath)"
          >
            {{ undoing ? "撤回中…" : "撤回此文件修改" }}
          </button>
          <button type="button" class="btn btn-sm" @click="emit('close')">关闭</button>
        </div>
      </div>
    </div>
  </div>
</template>
