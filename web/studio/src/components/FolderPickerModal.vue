<script setup lang="ts">
import { onMounted, ref } from "vue";
import { apiGet, apiPost } from "../api/client";
import { applyState, toast } from "../stores/studio";

const props = defineProps<{ open: boolean }>();
const emit = defineEmits<{ (e: "close"): void }>();

interface FsEntry {
  name: string;
  path: string;
  is_drive?: boolean;
}
interface ShortcutItem {
  label: string;
  path: string;
}
interface DiscoveredDir {
  path: string;
  name?: string;
  already_added?: boolean;
}

const accessMode = ref<"readwrite" | "readonly">("readwrite");
const manualPath = ref("");
const currentPath = ref("");
const parentPath = ref("");
const shortcuts = ref<ShortcutItem[]>([]);
const entries = ref<FsEntry[]>([]);
const discovered = ref<DiscoveredDir[]>([]);
const newDirName = ref("");
const busy = ref(false);
const mode = ref<"browse" | "discover">("browse");

async function loadTree(target = ""): Promise<void> {
  const q = target ? `?path=${encodeURIComponent(target)}` : "";
  const res = await apiGet<{
    current_path?: string;
    parent_path?: string;
    shortcuts?: ShortcutItem[];
    entries?: FsEntry[];
  }>(`/api/studio/fs-tree${q}`);
  if (!res.ok) {
    toast(res.error || "读取目录失败", "error");
    return;
  }
  currentPath.value = res.current_path || "";
  parentPath.value = res.parent_path || "";
  shortcuts.value = res.shortcuts || [];
  entries.value = res.entries || [];
  if (res.current_path) manualPath.value = res.current_path;
}

async function loadDiscover(): Promise<void> {
  const res = await apiGet<{ directories?: DiscoveredDir[] }>(
    "/api/studio/workspaces/discover?max_results=24",
  );
  if (res.ok) discovered.value = res.directories || [];
}

async function addPath(targetPath: string): Promise<void> {
  const clean = targetPath.trim();
  if (!clean || busy.value) return;
  busy.value = true;
  try {
    const res = await apiPost("/api/studio/workspace", {
      action: "add",
      path: clean,
      access: accessMode.value,
    });
    if (!res.ok) {
      toast(res.error || "添加目录失败", "error");
      return;
    }
    applyState(res);
    toast(res.message || "已添加工作目录", "ok");
    emit("close");
  } finally {
    busy.value = false;
  }
}

async function pickNative(): Promise<void> {
  busy.value = true;
  try {
    const res = await apiPost<{ added?: boolean; selected_path?: string }>(
      "/api/studio/workspaces/pick_native",
      { add_immediately: true, access: accessMode.value },
    );
    if (!res.ok) {
      toast(res.error || "未选择目录", "info");
      return;
    }
    if (res.added) {
      applyState(res);
      toast(res.message || "已添加所选目录", "ok");
      emit("close");
    }
  } finally {
    busy.value = false;
  }
}

async function createSubdir(): Promise<void> {
  const name = newDirName.value.trim();
  if (!currentPath.value || !name || busy.value) return;
  busy.value = true;
  try {
    const res = await apiPost<{ created_path?: string }>("/api/studio/workspace", {
      action: "mkdir",
      parent: currentPath.value,
      name,
    });
    if (!res.ok) {
      toast(res.error || "创建目录失败", "error");
      return;
    }
    newDirName.value = "";
    toast(res.message || "已创建目录", "ok");
    await loadTree(currentPath.value);
  } finally {
    busy.value = false;
  }
}

onMounted(() => {
  void loadTree("");
  void loadDiscover();
});
</script>

<template>
  <div v-if="open" class="modal-backdrop" @click.self="emit('close')">
    <div class="modal-card stack">
      <div class="row-between">
        <h2 class="card-title" style="font-size: 16px;">添加工作目录</h2>
        <button type="button" class="btn btn-sm btn-ghost" @click="emit('close')">关闭</button>
      </div>

      <div class="row">
        <select v-model="accessMode" class="select">
          <option value="readwrite">可读写工作目录</option>
          <option value="readonly">只读参考目录</option>
        </select>
        <input
          v-model="manualPath"
          type="text"
          class="input flex-1"
          placeholder="输入本机绝对路径"
          @keydown.enter.prevent="addPath(manualPath)"
        />
        <button type="button" class="btn btn-primary" :disabled="busy || !manualPath.trim()" @click="addPath(manualPath)">
          添加
        </button>
      </div>

      <div class="row-between">
        <div class="subtabs">
          <button type="button" class="subtab" :class="{ active: mode === 'browse' }" @click="mode = 'browse'">
            浏览目录树
          </button>
          <button type="button" class="subtab" :class="{ active: mode === 'discover' }" @click="mode = 'discover'">
            推荐项目目录
          </button>
        </div>
        <button type="button" class="btn btn-sm" :disabled="busy" @click="pickNative">
          系统弹窗选目录
        </button>
      </div>

      <template v-if="mode === 'browse'">
        <div class="row" v-if="shortcuts.length">
          <button
            v-for="sc in shortcuts"
            :key="sc.path"
            type="button"
            class="pill-btn"
            @click="loadTree(sc.path)"
          >
            {{ sc.label }}
          </button>
        </div>
        <div class="row">
          <button type="button" class="btn btn-sm" :disabled="!parentPath" @click="loadTree(parentPath)">
            返回上级
          </button>
          <code style="font-size: 12px; color: var(--ink-secondary); word-break: break-all;">
            {{ currentPath || "请选择盘符或快捷目录" }}
          </code>
        </div>
        <ul class="list" style="max-height: 240px; overflow: auto;">
          <li v-if="!entries.length" class="list-empty">当前目录无子文件夹</li>
          <li v-for="entry in entries" :key="entry.path" class="list-item">
            <button type="button" class="btn btn-sm btn-ghost" @click="loadTree(entry.path)">
              📁 {{ entry.name }}
            </button>
            <button type="button" class="btn btn-sm" :disabled="busy" @click="addPath(entry.path)">
              选择此目录
            </button>
          </li>
        </ul>
        <div v-if="currentPath" class="row">
          <input
            v-model="newDirName"
            type="text"
            class="input flex-1"
            placeholder="在当前目录新建子文件夹名"
            @keydown.enter.prevent="createSubdir"
          />
          <button type="button" class="btn btn-sm" :disabled="busy || !newDirName.trim()" @click="createSubdir">
            新建目录
          </button>
        </div>
      </template>

      <template v-else>
        <ul class="list" style="max-height: 260px; overflow: auto;">
          <li v-if="!discovered.length" class="list-empty">未发现常见项目目录</li>
          <li v-for="d in discovered" :key="d.path" class="list-item">
            <div style="min-width: 0; flex: 1;">
              <div style="font-weight: 500;">{{ d.name || d.path }}</div>
              <div style="font-size: 11.5px; color: var(--ink-muted); word-break: break-all;">{{ d.path }}</div>
            </div>
            <span v-if="d.already_added" class="badge badge-ok">已添加</span>
            <button v-else type="button" class="btn btn-sm" :disabled="busy" @click="addPath(d.path)">
              添加
            </button>
          </li>
        </ul>
      </template>
    </div>
  </div>
</template>
