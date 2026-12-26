<script setup>
// Один товар в форме документа: название, справка справа и поля количества.
import AppIcon from '../AppIcon.vue';
import {tx} from '../i18n/index.js';
import {vNewLine} from './fields.js';
defineProps({product: {type: Object, required: true}, removable: Boolean});
const emit = defineEmits(['remove']);
</script>
<template>
  <section v-new-line class="doc-line" :aria-label="product.name">
    <header>
      <div><b>{{ product.name }}</b><small>{{ [product.sku, product.manufacturer].filter(Boolean).join(' · ') }}</small></div>
      <div class="doc-line-side"><div><slot name="side"/></div>
        <button v-if="removable" type="button" class="icon-btn" :aria-label="tx('Убрать товар {name}', {name: product.name})" @click="emit('remove')"><AppIcon name="x"/></button></div>
    </header>
    <slot/>
  </section>
</template>
