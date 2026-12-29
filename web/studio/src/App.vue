<script setup lang="ts">
import { onMounted } from "vue";
import { initStudioStore, useStudioStore } from "./stores/studio";
import TopBar from "./components/TopBar.vue";
import LockScreen from "./components/LockScreen.vue";
import ConsentModal from "./components/ConsentModal.vue";
import ToastBar from "./components/ToastBar.vue";
import DashboardView from "./views/DashboardView.vue";
import SettingsView from "./views/SettingsView.vue";

const { store, isLocked } = useStudioStore();

onMounted(() => {
  initStudioStore();
});
</script>

<template>
  <div class="app-shell">
    <TopBar />
    <main class="main-container">
      <LockScreen v-if="isLocked" />
      <template v-else>
        <DashboardView v-if="store.activeTab === 'dashboard'" />
        <SettingsView v-else />
      </template>
    </main>
    <ConsentModal v-if="!isLocked" />
    <ToastBar />
  </div>
</template>
