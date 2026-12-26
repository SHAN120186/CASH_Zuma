<script setup>
import {tx} from '../i18n/index.js';
defineProps({data: {type: Object, required: true}, busy: Boolean});
const emit = defineEmits(['open']);
</script>
<template>
  <div v-if="data.pages > 1" class="pagination">
    <span>{{ tx('Найдено: {total} · Страница {page} из {pages}', {total: data.total, page: data.page, pages: data.pages}) }}</span>
    <div class="actions">
      <button type="button" class="secondary tiny" :disabled="data.page <= 1 || busy" @click="emit('open', data.page - 1)">← {{ tx('Назад') }}</button>
      <button type="button" class="secondary tiny" :disabled="data.page >= data.pages || busy" @click="emit('open', data.page + 1)">{{ tx('Далее') }} →</button>
    </div>
  </div>
</template>
