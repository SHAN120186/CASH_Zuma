<script setup>
// One lazily loaded chunk for every place of the New Year look; nobody downloads it out of season.
// part: login - winter Tashkent behind the sign-in text; choice - winter morning under the companies;
//       bar - garland under the top bar; badge - days left and the switch for this browser.
import {computed, onMounted, onUnmounted, ref, watchEffect} from 'vue';
import {tx} from '../i18n/index.js';
import {season, seasonTexts, hideNewYear} from './season.js';
import {signInScene, morningScene, cssImages, treeIcon} from './art.js';
import './newyear.css';

const props = defineProps({part: {type: String, required: true}});
const texts = computed(() => seasonTexts(season.value));
const narrow = ref(false), visible = ref(210), tucked = ref(false), open = ref(false), box = ref(null);
// The markup comes from art.js only: numbers and fixed shapes, never text entered by people.
const picture = computed(() => props.part === 'login' ? signInScene(season.value, {narrow: narrow.value, visible: visible.value, label: tx('1 января')})
  : props.part === 'choice' ? morningScene(season.value, narrow.value) : '');

let media, width = 0;
// The phone drawing is 390x210 and fills the panel; a low panel shows only its lower part.
function resize() {
  const area = props.part === 'login' ? box.value?.getBoundingClientRect?.() : null;
  if (width === window.innerWidth) return; // the address bar changes only the height: keep the picture still
  width = window.innerWidth; narrow.value = !!media?.matches;
  if (narrow.value && area?.width && area.height) visible.value = Math.round(area.height / Math.max(area.width / 390, area.height / 210));
}
const scroll = () => {tucked.value = window.scrollY > 12;};
const outside = event => {if (open.value && !box.value?.contains(event.target)) open.value = false;};
onMounted(() => {
  media = window.matchMedia?.('(max-width:920px)'); resize(); window.addEventListener('resize', resize);
  if (props.part === 'bar') {scroll(); window.addEventListener('scroll', scroll, {passive: true});}
  if (props.part === 'badge') document.addEventListener('pointerdown', outside);
});
onUnmounted(() => {
  window.removeEventListener('resize', resize);
  window.removeEventListener('scroll', scroll); document.removeEventListener('pointerdown', outside);
});
watchEffect(() => {
  const style = globalThis.document?.documentElement?.style;
  if (style) for (const [name, value] of Object.entries(cssImages(season.value))) style.setProperty(name, value);
});
</script>

<template>
  <div v-if="part==='login'" ref="box" class="ny-login" aria-hidden="true" v-html="picture"></div>
  <div v-else-if="part==='choice'" class="ny-morning" aria-hidden="true" v-html="picture"></div>
  <div v-else-if="part==='bar'" v-show="season.toys" class="ny-garland" :class="{tucked}" aria-hidden="true"><i></i><i></i><i></i></div>
  <div v-else ref="box" class="ny-badge-box" @keydown.esc="open=false">
    <button type="button" class="ny-badge" :aria-expanded="open" :aria-label="texts.badge" @click="open=!open"><span class="ny-icon" aria-hidden="true" v-html="treeIcon"></span><span class="ny-badge-text">{{texts.badge}}</span></button>
    <div v-if="open" class="ny-pop" role="dialog" :aria-label="texts.greeting">
      <b>{{texts.greeting}}</b>
      <p>{{tx('Отчёты, заявки и согласования работают как обычно. С 7 января сайт сам вернётся к обычному виду.')}}</p>
      <button type="button" class="secondary" @click="hideNewYear">{{tx('Убрать оформление у меня')}}</button>
    </div>
  </div>
</template>
