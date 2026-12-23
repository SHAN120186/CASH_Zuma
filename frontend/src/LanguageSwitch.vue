<script setup>
import {ref} from 'vue';
import {LANGUAGES, lang, setLang, tx} from './i18n/index.js';
defineProps({compact: {type: Boolean, default: false}});
// Uzbek is a separate chunk: the first switch may wait for it, and an old tab
// after a deploy may fail to load it. The interface then stays Russian, so the
// message carries its own Uzbek text: the dictionary is what failed to load.
const pending = ref(null), failed = ref(false);
async function choose(code) {
  failed.value = false;
  pending.value = code;
  const result = await setLang(code);
  if (pending.value !== code) return;
  pending.value = null;
  failed.value = result !== code;
}
</script>

<template>
  <div class="lang-switch" :class="{compact}" role="group" :aria-label="tx('Язык интерфейса')">
    <button v-for="item in LANGUAGES" :key="item.code" type="button" :class="{on: lang===item.code}" :aria-pressed="lang===item.code" :aria-busy="pending===item.code" :lang="item.code" :title="item.name" @click="choose(item.code)">{{item.short}}</button>
    <span v-if="failed" class="lang-error" role="alert">{{tx('Узбекский язык не загрузился. Повторите или обновите страницу.')}}<span lang="uz">Oʻzbek tili yuklanmadi. Qayta urinib koʻring yoki sahifani yangilang.</span></span>
  </div>
</template>

<style scoped>
.lang-switch{position:relative;display:inline-flex;gap:2px;padding:3px;border:1px solid var(--line);border-radius:999px;background:var(--surface)}
.lang-switch button{min-height:30px;padding:0 11px;border:0;border-radius:999px;background:transparent;color:var(--muted);font-size:12px;font-weight:700;letter-spacing:.04em;box-shadow:none}
.lang-switch button:hover{color:var(--text);background:var(--surface-muted)}
.lang-switch button.on{background:var(--primary);color:#fff}
.lang-switch.compact button{min-height:26px;padding:0 9px}
.lang-error{position:absolute;top:calc(100% + 6px);right:0;z-index:30;width:max-content;max-width:260px;padding:6px 10px;border-radius:8px;background:var(--badl);color:var(--bad);font-size:12px;font-weight:600;line-height:1.35}
.lang-error span{display:block;margin-top:4px}
</style>
