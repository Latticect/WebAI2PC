<script setup lang="ts">
import { ref } from "vue";
import { unlockStudio } from "../stores/studio";

const password = ref("");
const showPassword = ref(false);
const submitting = ref(false);
const errorMsg = ref("");

async function onSubmit(): Promise<void> {
  const pw = password.value.trim();
  if (!pw || submitting.value) return;
  submitting.value = true;
  errorMsg.value = "";
  try {
    const res = await unlockStudio(pw);
    if (!res.ok) {
      errorMsg.value = res.error || "密码不正确";
      return;
    }
    password.value = "";
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <section id="remote-lock-panel" class="card lock-wrap">
    <h1 class="card-title" style="font-size: 18px;">解锁 WebAI2PC Studio</h1>
    <p class="card-desc" style="margin-bottom: 14px;">
      当前为远程管理会话，请输入后台登录密码（<code>COSMOS_STUDIO_PASSWORD</code> 或 20 位备用口令）。
    </p>
    <form id="remote-unlock-form" class="stack-sm" @submit.prevent="onSubmit">
      <div class="row">
        <input
          id="remote-pw-input"
          v-model="password"
          :type="showPassword ? 'text' : 'password'"
          class="input flex-1"
          placeholder="输入后台登录密码"
          autocomplete="current-password"
          required
        />
        <button
          type="button"
          class="btn"
          @click="showPassword = !showPassword"
        >
          {{ showPassword ? "隐藏" : "显示" }}
        </button>
      </div>
      <div v-if="errorMsg" class="callout callout-danger">{{ errorMsg }}</div>
      <button
        type="submit"
        class="btn btn-primary"
        :disabled="submitting || !password.trim()"
      >
        {{ submitting ? "验证中…" : "解锁进入后台" }}
      </button>
    </form>
  </section>
</template>
