// New Year look of the interface: which day it is in Tashkent and what is shown.
// 23.12-01.01  garland, lights and gifts; one more lamp of the sign-in chart every day
// 02.01-06.01  calm winter: snow and mountains, no garland and no toys
// from 07.01   the usual interface, without a new release
// Pure dates and texts live here; the drawings load on demand from NewYear.vue.
import {ref, computed} from 'vue';
import {tx, N_} from '../i18n/index.js';

export const SEASON = Object.freeze({start: '2026-12-23', eve: '2026-12-31', holiday: '2027-01-01', last: '2027-01-06'});
const LAMPS = 10; // the sign-in chart has ten points: 23 December ... 1 January
const STORAGE_KEY = 'cash-zuma-new-year';

const dayNumber = day => Date.UTC(+day.slice(0, 4), +day.slice(5, 7) - 1, +day.slice(8, 10)) / 864e5;

export function tashkentDay(now = new Date()) {
  return now.toLocaleDateString('en-CA', {timeZone: 'Asia/Tashkent'});
}

export function seasonState(day) {
  const active = day >= SEASON.start && day <= SEASON.last;
  const daysLeft = dayNumber(SEASON.eve) - dayNumber(day);
  const phase = !active ? 'off' : daysLeft > 0 ? 'before' : daysLeft === 0 ? 'eve' : day === SEASON.holiday ? 'holiday' : 'after';
  const toys = active && day <= SEASON.holiday;
  return {day, active, phase, toys, daysLeft, lamps: toys ? Math.min(LAMPS, dayNumber(day) - dayNumber(SEASON.start) + 1) : 0};
}

// 1 день, 2-4 дня, 5-8 дней: the countdown never shows more. Uzbek keeps one form.
const COUNTDOWN = [
  {badge: N_('До Нового года {n} день'), lead: N_('До Нового года {n} день. Каждый день на графике загорается ещё одна лампочка.')},
  {badge: N_('До Нового года {n} дня'), lead: N_('До Нового года {n} дня. Каждый день на графике загорается ещё одна лампочка.')},
  {badge: N_('До Нового года {n} дней'), lead: N_('До Нового года {n} дней. Каждый день на графике загорается ещё одна лампочка.')},
];
const countdown = n => COUNTDOWN[n === 1 ? 0 : n < 5 ? 1 : 2];

export function seasonTexts(state) {
  if (state.phase === 'before') return {
    title: [tx('Деньги под контролем.'), tx('Новый год — по плану.')],
    lead: tx(countdown(state.daysLeft).lead, {n: state.daysLeft}), badge: tx(countdown(state.daysLeft).badge, {n: state.daysLeft}),
    greeting: tx('С наступающим Новым годом!'),
  };
  if (state.phase === 'eve') return {
    title: [tx('Деньги под контролем.'), tx('Новый год — сегодня.')],
    lead: tx('Спасибо за работу в 2026 году. Увидимся в новом!'),
    badge: tx('Новый год — сегодня в полночь'), greeting: tx('С наступающим Новым годом!'),
  };
  if (state.active) return {
    title: [tx('С Новым 2027 годом!'), tx('Деньги под контролем.')],
    lead: tx('Пусть план сходится с фактом, а согласования проходят с первого раза.'),
    badge: tx('С Новым 2027 годом!'), greeting: tx('С Новым 2027 годом!'),
  };
  return null;
}

function storage() {
  try {return globalThis.localStorage ?? null;} catch {return null;}
}
function hiddenHere() {
  try {return storage()?.getItem?.(STORAGE_KEY) === 'off';} catch {return false;}
}

const today = ref(tashkentDay());
const hidden = ref(hiddenHere());
const stopped = ref(false);

export const season = computed(() => seasonState(today.value));
export const festive = computed(() => season.value.active && !hidden.value && !stopped.value);

// Called with every version check (once a minute): midnight switches the look without a reload.
export function refreshSeason(release, now = new Date()) {
  today.value = tashkentDay(now);
  if (release) stopped.value = release.new_year === false;
}

// The choice belongs to this browser; without storage it lasts until the page is reloaded.
export function hideNewYear() {
  hidden.value = true;
  try {storage()?.setItem?.(STORAGE_KEY, 'off');} catch { /* private mode */ }
}
export function showNewYear() {
  hidden.value = false;
  try {storage()?.removeItem?.(STORAGE_KEY);} catch { /* private mode */ }
}
export const newYearHidden = computed(() => season.value.active && hidden.value && !stopped.value);
