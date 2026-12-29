<script setup lang="ts">
import { dismissToast, useStudioStore } from "../stores/studio";

const { store } = useStudioStore();
</script>

<template>
  <div class="toast-container" aria-live="polite">
    <div
      v-for="item in store.toasts"
      :key="item.id"
      class="toast"
      :class="item.kind"
      @click="dismissToast(item.id)"
    >
      {{ item.message }}
    </div>
  </div>
</template>
