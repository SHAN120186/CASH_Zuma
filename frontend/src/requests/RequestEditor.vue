<script setup>
// Форма заявки на оплату — одно окно: поля, три блока вложений, «Сохранить черновик» и «Отправить на согласование».
// Порядок сохранения (черновик → файлы → отправка) и повтор после ошибки — в saveFlow.js.
import {ref, computed, watch, onMounted, onUnmounted, nextTick} from 'vue';
import {PRIORITY_TERMS, DEPARTMENTS, CHANNELS, DOC_KINDS, requiredDocs, SINGLE_DOCS, DOC_ACCEPT, accountsFor, minDue, budgetRows, budgetNote,
        periodLabel, fileProblem, fileSize} from './workflow.js';
import {createSaveState, requestBody, saveRequest, removeSavedDocument, missingRequired} from './saveFlow.js';
import {tx, N_,lang} from '../i18n/index.js';
import MoneyInput from '../MoneyInput.vue';
import {cashFundingAmounts, cashFundingBody, fundingBankAccounts} from './cashFunding.js';
import {cardAmounts, units} from './treasury.js';

const props = defineProps({
  api: {type: Function, required: true},
  boot: {type: Object, required: true},
  company: {type: Object, default: null},
  request: {type: Object, default: null},
  currency: {type: String, default: 'UZS'},
  money: {type: Function, required: true},
  companyUrl: {type: Function, required: true},
});
const emit = defineEmits(['close', 'saved', 'open-card']);

const r = props.request;
const state = createSaveState(r);
const sentMode = state.mode === 'sent';
// По умолчанию — банковский счёт выбранной валюты, затем касса, затем любой счёт.
const selectable = computed(() => props.boot.accounts.filter(a => !a.hidden_from_list || a.id === r?.account_id));
const firstAccount = selectable.value.find(a => a.currency === props.currency && a.kind === 'bank')
  || selectable.value.find(a => a.currency === props.currency && ['bank', 'cash'].includes(a.kind)) || selectable.value.find(a => ['bank', 'cash'].includes(a.kind));
const form = ref(r ? {
  channel: r.channel || r.account_kind, currency: r.currency, account_id: r.account_id, category_id: r.category_id,
  amount: r.amount, counterparty: r.counterparty, purpose: r.purpose, priority: r.priority, date: r.date, project: r.project || '', department: r.department || '', reason: '', cash_funding: cashFundingBody(r.cash_funding),
} : {
  channel: firstAccount?.kind || 'bank', currency: firstAccount?.currency || props.currency, account_id: firstAccount?.id ?? null,
  category_id: props.boot.categories.find(c => c.type === 'outcome' && !c.retired)?.id ?? null, amount: '', counterparty: '', purpose: '',
  priority: 'normal', date: minDue(props.boot.due_minimums, 'normal'), project: '', department: '', cash_funding: null,
});
const error = ref(''), notice = ref(''), saving = ref(false), step = ref(''), blocked = ref(''), card = ref(null), dialog = ref(null);
let lastCardPlan = null;
// Номер появляется, когда форма создала черновик (например, до ошибки загрузки файла).
const number = ref(r?.number || null), status = ref(r?.status || null);
// Сохранённые (действующие) файлы заявки и выбранные, ещё не загруженные.
const saved = ref((r?.documents_list || []).filter(d => d.current));
const files = ref([]);
let fileKey = 0;
// Сроки считает сервер по календарю; при открытии формы берём свежие (календарь мог измениться).
const dues = ref(props.boot.due_minimums || {});
const departmentCatalog=ref(props.boot.department_catalog?.items||Object.entries(DEPARTMENTS).map(([code,name])=>({code,name_ru:name,name_uz:'',active:true})));
const departmentOptions=computed(()=>departmentCatalog.value.filter(x=>x.active||x.code===form.value.department));
const openedCompanyId = props.company?.id;
const fundingFrozen = computed(() => !!r?.cash_funding && r.cash_funding.state !== 'unfunded');
const batchFunding = computed(() => form.value.cash_funding?.mode === 'batch');
const fundingAccounts = computed(() => fundingBankAccounts(props.boot.accounts.filter(a => !a.hidden_from_list || a.id === r?.cash_funding?.bank_account_id), form.value.currency, props.company?.id));
const paymentMethod = computed({get: () => form.value.cash_funding ? 'cash_bank' : form.value.channel, set: value => {
  if (fundingFrozen.value) return;
  if (value === 'cash_bank' && form.value.cash_funding) return;
  const gross = form.value.cash_funding?.gross_amount ?? form.value.amount;
  form.value.channel = value === 'cash_bank' ? 'cash' : value;
  form.value.amount = gross;
  form.value.cash_funding = value === 'cash_bank' ? {mode: 'single', bank_account_id: fundingAccounts.value[0]?.id ?? null, gross_amount: gross || '', fee_percent: '1', fee_category_id: null} : null;
  // План оплаты картой есть только у канала «Корпоративная карта»; при смене канала сервер его удаляет.
  // Введённый план сохраняется в форме и возвращается, если канал карты выбран снова.
  if (form.value.card) lastCardPlan = form.value.card;
  form.value.card = value === 'card' ? (form.value.card || lastCardPlan || {fee_percent: '0', fee_category_id: defaultCardFeeCategory()}) : null;
}});
const fundingAmounts = computed(() => form.value.cash_funding ? cashFundingAmounts(form.value.cash_funding.gross_amount, form.value.cash_funding.fee_percent) : null);
const fundingProblem = computed(() => {
  if (!form.value.cash_funding) return '';
  if (fundingAmounts.value?.error) return fundingAmounts.value.error;
  if (!fundingAccounts.value.some(account => account.id === Number(form.value.cash_funding.bank_account_id))) return N_('Выберите банковский счёт той же компании и валюты.');
  if (!feeCategories.value.some(category => category.id === Number(form.value.cash_funding.fee_category_id))) return N_('Выберите действующую расходную статью комиссии.');
  return '';
});
watch(() => [form.value.cash_funding?.gross_amount, form.value.cash_funding?.fee_percent], () => {
  if (form.value.cash_funding && !fundingFrozen.value) form.value.amount = fundingAmounts.value?.net_amount || '';
});
watch(() => form.value.currency, () => {
  if (!form.value.cash_funding || fundingFrozen.value) return;
  if (!fundingAccounts.value.some(account => account.id === Number(form.value.cash_funding.bank_account_id))) form.value.cash_funding.bank_account_id = fundingAccounts.value[0]?.id ?? null;
});
watch(() => props.company?.id, value => { if (value !== openedCompanyId) blocked.value = 'company_changed'; });

// Старые заявки не содержат ИНН: в них по умолчанию останется пустое поле.
const partyInn = ref(r?.counterparty_inn || ''), partyMatches = ref([]), partyStatus = ref('');
let partyTimer = null, partySequence = 0, selectedParty = r?.counterparty_inn ? {inn:r.counterparty_inn,name:r.counterparty} : null;
function manualPartyChanged() {
  clearTimeout(partyTimer);partySequence++;
  // ИНН, введённый вручную без выбранного контрагента, принадлежит текущему
  // вводу и остаётся при заполнении имени. Ранее привязанный ИНН очищаем,
  // когда пользователь изменяет название выбранного контрагента.
  if(selectedParty && form.value.counterparty !== selectedParty.name){partyInn.value = '';selectedParty = null;}
  partyMatches.value = [];partyStatus.value = '';
}
function chooseParty(party) {
  selectedParty = {inn: party.inn, name: party.name};
  partyInn.value = party.inn;
  form.value.counterparty = party.name;
  partyMatches.value = [];
  partyStatus.value = 'selected';
}
watch(() => [partyInn.value, props.company?.id], ([inn, companyId], [, previousCompanyId] = []) => {
  clearTimeout(partyTimer);
  const sequence = ++partySequence;
  partyMatches.value = [];
  if (selectedParty && (inn !== selectedParty.inn || companyId !== previousCompanyId)) {
    if (form.value.counterparty === selectedParty.name) form.value.counterparty = '';
    selectedParty = null;
  }
  if (selectedParty && inn === selectedParty.inn) { partyStatus.value = 'selected'; return; }
  partyStatus.value = '';
  if (!/^\d{1,20}$/.test(inn)) return;
  partyStatus.value = 'loading';
  const nameAtSearch = form.value.counterparty;
  partyTimer = setTimeout(async () => {
    try {
      const result = await props.api('/api/request-counterparties?' + new URLSearchParams({inn}));
      if (sequence !== partySequence) return;
      const items = Array.isArray(result.items) ? result.items : [];
      const exact = items.filter(p => p.inn === inn);
      // Ручной ввод после начала поиска не должен пропасть из-за позднего ответа.
      if (exact.length === 1 && form.value.counterparty === nameAtSearch) { chooseParty(exact[0]); return; }
      partyMatches.value = items;
      partyStatus.value = items.length ? 'matches' : 'empty';
    } catch {
      if (sequence === partySequence) partyStatus.value = 'error';
    }
  }, 300);
});

const accountOptions = computed(() => accountsFor(selectable.value, form.value.channel, form.value.currency));
// Подсказка следует реальному счёту, как и серверная проверка валюты/канала.
// ИНН уже необязателен; смена счёта не должна стирать введённые реквизиты.
const foreignBank = computed(() => {
  const account = props.boot.accounts.find(a => a.id === form.value.account_id);
  return account?.kind === 'bank' && ['USD', 'EUR'].includes(account.currency);
});
const outcomeCategories = computed(() => props.boot.categories.filter(c => c.type === 'outcome' && (!c.retired || c.id === form.value.category_id)));
const feeCategories = computed(() => outcomeCategories.value.filter(category => !category.retired && category.activity !== 'unclassified'));
// Корпоративная карта: остаток только для чтения, процент и статья комиссии, итог списания с карты.
const cardMode = computed(() => form.value.channel === 'card');
const fxRequest = computed(() => form.value.channel === 'bank' && form.value.currency !== 'UZS');
const cardLoadFailed = ref(false);
function defaultCardFeeCategory() { return feeCategories.value.find(category => /комисс/i.test(category.name))?.id ?? null; }
const cardFigures = computed(() => cardMode.value && form.value.card && String(form.value.amount ?? '').trim() ? cardAmounts(form.value.amount, form.value.card.fee_percent) : null);
const cardProblem = computed(() => {
  if (!cardMode.value || cardLoadFailed.value) return '';
  if (!form.value.card) return N_('Загружаем параметры оплаты картой…');
  if (cardFigures.value?.error) return cardFigures.value.error;
  if (cardFigures.value && units(cardFigures.value.fee_amount) > 0n && !feeCategories.value.some(category => category.id === Number(form.value.card.fee_category_id)))
    return N_('Выберите статью комиссии за оплату корпоративной картой.');
  return '';
});
const cardBalance = ref(null), cardBalanceError = ref('');
let balanceTimer = null, balanceKey = '';
watch(() => cardMode.value ? [form.value.account_id, cardFigures.value?.amount || '', form.value.card?.fee_percent ?? ''].join('|') : '', value => {
  clearTimeout(balanceTimer); balanceKey = value;
  const accountId = form.value.account_id;
  if (!value || !accountId) { cardBalance.value = null; return; }
  balanceTimer = setTimeout(async () => {
    const params = new URLSearchParams({account_id: String(accountId)});
    if (cardFigures.value && !cardFigures.value.error) { params.set('amount', cardFigures.value.amount); params.set('fee_percent', String(form.value.card?.fee_percent || '0').replace(',', '.')); }
    if (state.id != null) params.set('request_id', String(state.id));
    try {
      const result = await props.api('/api/treasury/card-balance?' + params);
      if (balanceKey === value) { cardBalance.value = result; cardBalanceError.value = ''; }
    } catch (e) { if (balanceKey === value) { cardBalance.value = null; cardBalanceError.value = e.message; } }
  }, 300);
}, {immediate: true});
const earliest = computed(() => minDue(dues.value, form.value.priority));
const earliestLabel = computed(() => earliest.value ? earliest.value.split('-').reverse().join('.') : '');
const title = computed(() => r ? tx('Изменить {number}', {number: r.number}) : number.value ? tx('Черновик {number}', {number: number.value}) : tx('Новая заявка на оплату'));
const needsReason = computed(() => !!r);
const required = computed(() => requiredDocs(form.value.channel));
const missing = computed(() => missingRequired(saved.value, files.value, form.value.channel));
// Убрать сохранённый файл можно до отправки; после — в карточке заявки с причиной.
const canRemoveSaved = computed(() => !sentMode && state.id != null && ['draft', 'returned'].includes(status.value));
const savedOf = kind => saved.value.filter(d => d.kind === kind);
const pendingOf = kind => files.value.filter(f => f.kind === kind);
const replacing = kind => SINGLE_DOCS.includes(kind) && pendingOf(kind).length > 0;
const pickLabel = kind => kind === 'other' ? tx('Добавить файлы') : (savedOf(kind).length || pendingOf(kind).length ? tx('Заменить файл') : tx('Выбрать файл'));
const STEPS = {save: N_('Сохраняем заявку…'), upload: N_('Загружаем файлы…'), submit: N_('Отправляем на согласование…')};

// Счёт подбирается под канал и валюту; дата не раньше срока для приоритета.
watch(() => [form.value.channel, form.value.currency], () => {
  if (!accountOptions.value.some(a => a.id === form.value.account_id)) form.value.account_id = accountOptions.value[0]?.id ?? null;
});
watch(() => form.value.priority, () => {
  if (earliest.value) form.value.date = earliest.value;
});

// Бюджет выбранной статьи на период: лимит, использовано, резерв, доступно и остаток после заявки.
let timer = null, key = '';
watch(() => [form.value.account_id, form.value.category_id, form.value.amount, form.value.date, batchFunding.value].join('|'), value => {
  clearTimeout(timer); key = value; card.value = null;
  const {account_id, category_id, amount, date} = form.value;
  if (batchFunding.value || !account_id || !category_id || !(Number(amount) > 0) || !date) return;
  timer = setTimeout(async () => {
    try {
      const result = await props.api('/api/budget-check?' + new URLSearchParams({account_id, category_id, amount: String(amount), date}));
      if (key === value) card.value = result;
    } catch (e) { if (key === value) card.value = {error: e.message}; }
  }, 300);
}, {immediate: true});

async function digest(item) {
  // Отпечаток файла нужен, чтобы после потерянного ответа не загрузить тот же файл второй раз.
  try {
    if (!globalThis.crypto?.subtle) return;
    const hash = await crypto.subtle.digest('SHA-256', await item.file.arrayBuffer());
    item.sha256 = [...new Uint8Array(hash)].map(b => b.toString(16).padStart(2, '0')).join('');
  } catch { /* без отпечатка файл просто загрузится */ }
}

function choose(kind, event) {
  const picked = [...(event.target.files || [])];
  event.target.value = '';
  if (!picked.length) return;
  const problems = picked.map(fileProblem).filter(Boolean);
  if (problems.length) { error.value = problems.join(' '); return; }
  error.value = '';
  const items = (SINGLE_DOCS.includes(kind) ? picked.slice(0, 1) : picked)
    .map(file => ({key: 'f' + (++fileKey), kind, name: file.name, size: file.size, file, sha256: ''}));
  files.value = SINGLE_DOCS.includes(kind) ? [...files.value.filter(f => f.kind !== kind), ...items] : [...files.value, ...items];
  items.forEach(item => digest(files.value.find(f => f.key === item.key)));
}

function removePending(item) { files.value = files.value.filter(f => f.key !== item.key); }

async function removeSaved(doc) {
  error.value = ''; notice.value = '';
  try {
    await removeSavedDocument(props.api, state, doc);
    saved.value = saved.value.filter(d => d.id !== doc.id);
    notice.value = tx('Файл «{name}» убран из черновика.', {name: doc.filename});
  } catch (e) { error.value = e.message; }
}

function onUploaded(item, res) {
  files.value = files.value.filter(f => f.key !== item.key);
  if (!res) return;
  const doc = {id: res.id, kind: res.kind, filename: res.filename, version: res.version, url: res.url, current: true};
  saved.value = [...saved.value.filter(d => !(SINGLE_DOCS.includes(res.kind) && d.kind === res.kind)), doc];
}

function onServer(server) {
  saved.value = (server.documents_list || []).filter(d => d.current);
  status.value = server.status;
}

// Какая кнопка отправила форму: submitter, а в старых браузерах — последний клик (Enter нажимает кнопку по умолчанию).
const sendIntent = ref(false);
async function save(event) {
  if (saving.value || blocked.value) return;
  const send = event?.submitter?.dataset?.send ? event.submitter.dataset.send === '1' : sendIntent.value;
  error.value = ''; notice.value = '';
  if (props.company?.id !== openedCompanyId) { blocked.value = 'company_changed'; error.value = N_('Компания изменилась. Закройте форму и откройте новую заявку.'); return; }
  if (fundingProblem.value) { error.value = fundingProblem.value; return; }
  if (cardProblem.value) { error.value = cardProblem.value; return; }
  saving.value = true; step.value = 'save';
  try {
    const result = await saveRequest(props.api, state, {
      fields: requestBody({...form.value, counterparty_inn: partyInn.value}, props.company?.id), files: files.value, saved: saved.value,
      submit: send && !sentMode, reason: form.value.reason, onUploaded, onServer,
      onStep: s => { step.value = s; },
    });
    number.value = state.number; status.value = state.status;
    if (result.ok) { emit('saved', {id: result.id, number: result.number, submitted: result.submitted, resent: sentMode}); return; }
    error.value = result.message;
    if (['already_sent', 'closed', 'status_changed'].includes(result.code)) blocked.value = result.code;
    else if (state.created && result.step !== 'create') notice.value = tx('Черновик {number} сохранён. Уже загруженные файлы показаны в блоках ниже.', {number: state.number});
  } finally { saving.value = false; step.value = ''; }
}

function close() { if (!saving.value) emit('close'); }

function onKey(e) {
  if (e.key === 'Escape') { close(); return; }
  if (e.key !== 'Tab' || !dialog.value) return;
  const controls = [...dialog.value.querySelectorAll('button:not(:disabled),input:not(:disabled),select:not(:disabled),textarea:not(:disabled),a[href]')]
    .filter(n => n.getClientRects().length);
  const first = controls[0], last = controls.at(-1);
  if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last?.focus(); }
  else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first?.focus(); }
}
onMounted(async () => {
  document.addEventListener('keydown', onKey); await nextTick(); dialog.value?.querySelector('select,input:not(:disabled)')?.focus();
  try {
    const fresh = await props.api('/api/request-rules');
    const previousAutoDate = earliest.value;
    dues.value = fresh.due_minimums || dues.value;
    if(fresh.department_catalog)departmentCatalog.value=fresh.department_catalog.items;
    if (!r && earliest.value && (!form.value.date || form.value.date === previousAutoDate || form.value.date < earliest.value)) form.value.date = earliest.value;
  } catch { /* остаются сроки из загрузки страницы; сервер всё равно проверит дату */ }
  if (r && !r.documents_list) {
    try { saved.value = ((await props.api(`/api/requests/${r.id}`)).documents_list || []).filter(d => d.current); } catch { /* покажем без файлов */ }
  }
  // Сохранённые процент и статья комиссии карты. Пока они не загружены, форма их не отправляет:
  // сервер сохранит прежние параметры.
  if (r && (r.channel || r.account_kind) === 'card' && form.value.channel === 'card' && !form.value.card) {
    try {
      const plan = (await props.api(`/api/treasury/requests/${r.id}`)).card;
      if (form.value.channel === 'card' && !form.value.card) form.value.card = {fee_percent: plan?.fee_percent || '0', fee_category_id: plan?.fee_category_id ?? null};
    } catch { cardLoadFailed.value = true; }
  }
});
onUnmounted(() => { document.removeEventListener('keydown', onKey); clearTimeout(timer); clearTimeout(partyTimer); clearTimeout(balanceTimer); partySequence++; });
</script>

<template>
  <div class="modal-backdrop">
    <form ref="dialog" class="modal rq-editor" role="dialog" aria-modal="true" aria-labelledby="rq-editor-title" @submit.prevent="save">
      <div class="section-head"><h2 id="rq-editor-title">{{ title }}</h2>
        <button type="button" class="ghost icon-btn" :aria-label="tx('Закрыть')" :disabled="saving" @click="close">✕</button></div>
      <p v-if="sentMode" class="form-note">{{ tx('Заявка на согласовании. После сохранения она останется на согласовании, а проверка и согласования начнутся заново. Новый файл заменит прежний (прежняя версия останется в истории); убрать файл можно в карточке заявки с причиной.') }}</p>
      <p v-else class="form-note">{{ tx('Черновик можно сохранить без файлов. При отправке обязательность документов зависит от канала оплаты. Автор и последний редактор не согласуют свою заявку.') }}</p>
      <div class="form-grid">
        <label>{{ tx('Компания') }}<input :value="company?.name" disabled></label>
        <label>{{ tx('Канал оплаты') }}<select v-model="paymentMethod" :disabled="fundingFrozen" required><option v-for="(label, k) in CHANNELS" :key="k" :value="k">{{ tx(label) }}</option><option value="cash_bank">{{ tx('Наличные через банк') }}</option></select></label>
            <label v-if="form.cash_funding" class="wide">{{ tx('Назначение наличных') }}<select v-model="form.cash_funding.mode" :disabled="fundingFrozen" required><option value="single" :disabled="form.cash_funding.source==='counterparty'">{{ tx('Оплата одной заявки') }}</option><option value="batch">{{ tx('Пополнение кассы для нескольких заявок') }}</option></select></label>
        <label>{{ tx('Валюта') }}<select v-model="form.currency" :disabled="fundingFrozen" required><option v-for="c in ['UZS','USD','EUR']" :key="c" :value="c">{{ c }}</option></select></label>
        <label>{{ cardMode ? tx('Корпоративная карта') : tx('Счёт списания') }}<select v-model="form.account_id" required><option v-for="a in accountOptions" :key="a.id" :value="a.id">{{ a.name }}</option></select>
          <small v-if="!accountOptions.length" class="field-error">{{ cardMode ? tx('Нет корпоративной карты в выбранной валюте. Добавьте её в разделе «Банк и касса».') : tx('Нет счёта для выбранного канала и валюты.') }}</small></label>
        <section v-if="cardMode" class="wide treasury-card-editor" :aria-label="tx('Оплата корпоративной картой')">
          <div class="form-grid">
            <label>{{ tx('Остаток по карте') }}<input :value="cardBalance ? money(cardBalance.balance) + ' ' + cardBalance.currency : '—'" readonly aria-readonly="true" tabindex="-1"></label>
            <label>{{ tx('Доступно с учётом резервов') }}<input :value="cardBalance ? money(cardBalance.available) + ' ' + cardBalance.currency : '—'" readonly aria-readonly="true" tabindex="-1">
              <small v-if="cardBalance && Number(cardBalance.reserved) > 0" class="sub">{{ tx('Зарезервировано утверждёнными заявками: {value}', {value: money(cardBalance.reserved)}) }}</small></label>
            <template v-if="form.card">
              <label>{{ tx('Комиссия банка, %') }}<input v-model="form.card.fee_percent" inputmode="decimal" pattern="[0-9]+([.,][0-9]{1,2})?" required></label>
              <label>{{ tx('Статья комиссии') }}<select v-model="form.card.fee_category_id"><option :value="null">{{ tx('Без комиссии') }}</option><option v-for="category in feeCategories" :key="category.id" :value="category.id">{{ category.name }}</option></select></label>
            </template>
          </div>
          <p v-if="cardFigures && !cardFigures.error" class="notice" aria-live="polite">{{ tx('Комиссия: {fee}. Всего спишется с карты: {total} {currency}.', {fee: money(cardFigures.fee_amount), total: money(cardFigures.total), currency: form.currency}) }}</p>
          <p v-if="cardBalance && cardBalance.enough === false" class="warning" role="status">{{ tx('Сумма оплаты с комиссией больше доступного остатка карты на {shortage} {currency}. Оплату не проведут, пока карту не пополнят.', {shortage: money(cardBalance.shortage), currency: cardBalance.currency}) }}</p>
          <p v-if="cardBalanceError" class="field-error" role="status">{{ tx(cardBalanceError) }}</p>
          <p v-if="cardProblem && (form.card || !cardLoadFailed)" class="field-error" role="status">{{ tx(cardProblem) }}</p>
          <p v-if="cardLoadFailed" class="sub">{{ tx('Параметры комиссии карты не загрузились: при сохранении останутся прежние.') }}</p>
          <small class="sub">{{ tx('Остаток карты фиксируется в заявке при сохранении. Оплату и комиссию проводит расчётный бухгалтер, затем оплата попадает в реестр контроля бухгалтерии.') }}</small>
        </section>
        <p v-if="fxRequest" class="wide form-note treasury-fx-note">{{ tx('Валютная заявка: после согласования в карточке планируются конвертация сумов через блочный счёт, зачисление валюты и оплата поставщику, в том числе частями.') }}</p>
        <label>{{ tx('Отдел') }}<select v-model="form.department"><option value="">{{ tx('Выберите отдел') }}</option><option v-for="item in departmentOptions" :key="item.code" :value="item.code">{{lang==='uz'&&item.name_uz?item.name_uz:tx(item.name_ru)}}</option></select></label>
        <label>{{ tx('Статья расходов') }}<select v-model="form.category_id" required><option v-for="c in outcomeCategories" :key="c.id" :value="c.id">{{ c.name }}</option></select></label>
        <section v-if="form.cash_funding" class="wide cash-funding-editor" :aria-label="tx('Получение наличных из банка')">
          <div class="form-grid">
            <label>{{ tx('Банковский счёт') }}<select v-model="form.cash_funding.bank_account_id" :disabled="fundingFrozen" required><option v-for="account in fundingAccounts" :key="account.id" :value="account.id">{{ account.name }}</option></select></label>
            <label class="wide">{{ tx('Источник наличных') }}<select :value="form.cash_funding.source||'bank'" :disabled="fundingFrozen" @change="form.cash_funding.source=$event.target.value;form.cash_funding.source==='counterparty' && (form.cash_funding.mode='batch')"><option value="bank">{{ tx('Непосредственно из банка') }}</option><option value="counterparty">{{ tx('Через контрагента') }}</option></select></label>
            <template v-if="form.cash_funding.source==='counterparty'"><label>{{ tx('Фирма, передающая наличные') }}<input v-model="form.cash_funding.intermediary_name" :disabled="fundingFrozen" required minlength="3" maxlength="160"></label><label>{{ tx('ИНН фирмы-посредника') }}<input v-model="form.cash_funding.intermediary_inn" :disabled="fundingFrozen" maxlength="20"></label><p class="wide">{{ tx('Удержание относится к посреднику. Банковская комиссия проводится отдельно.') }}</p></template>
            <label>{{ tx('Всего списать с банка') }} · {{ form.currency }}<MoneyInput v-model="form.cash_funding.gross_amount" :disabled="fundingFrozen" required /></label>
            <label>{{ tx('Комиссия от суммы списания, %') }}<input v-model="form.cash_funding.fee_percent" inputmode="decimal" pattern="[0-9]+([.,][0-9]{1,2})?" :disabled="fundingFrozen" required></label>
            <label>{{ tx('Статья комиссии') }}<select v-model="form.cash_funding.fee_category_id" :disabled="fundingFrozen" required><option :value="null" disabled>{{ tx('Выберите статью комиссии') }}</option><option v-for="category in feeCategories" :key="category.id" :value="category.id">{{ category.name }}</option></select></label>
          </div>
          <p v-if="fundingAmounts && !fundingAmounts.error" class="notice" aria-live="polite">{{ tx(batchFunding ? N_('Комиссия: {fee}. В кассу: {net} {currency}.') : N_('Комиссия: {fee}. Наличная заявка: {net} {currency}.'), {fee: money(fundingAmounts.fee_amount), net: money(fundingAmounts.net_amount), currency: form.currency}) }}</p>
          <p v-if="fundingProblem" class="field-error" role="status">{{ tx(fundingProblem) }}</p>
          <small class="sub">{{ batchFunding ? tx('Пополнение не является отдельным расходом. После получения наличных выберите согласованные заявки; расходы учитываются по их статьям, комиссия — отдельно.') : tx('Комиссия входит в списание банка. Заявка оплачивается из кассы после подтверждения получения наличных.') }}</small>
        </section>
        <label>{{ batchFunding ? tx('Сумма пополнения кассы') : form.cash_funding ? tx('Сумма наличной заявки') : tx('Сумма') }}<MoneyInput v-model="form.amount" :readonly="!!form.cash_funding" required /></label>
        <label>{{ foreignBank ? tx('ИНН контрагента (необязательно)') : tx('ИНН контрагента') }}<input v-model.trim="partyInn" inputmode="numeric" pattern="[0-9]*" maxlength="20" autocomplete="off" aria-describedby="rq-inn-hint">
          <small id="rq-inn-hint" class="sub">{{ foreignBank ? tx('ИНН необязателен для USD и EUR. Для иностранного контрагента без ИНН введите название вручную.') : tx('Введите ИНН для поиска контрагента.') }}</small>
          <small v-if="partyStatus === 'loading'" class="sub" role="status">{{ tx('Ищем контрагента…') }}</small>
          <small v-else-if="partyStatus === 'empty'" class="sub" role="status">{{ tx('По этому ИНН контрагент не найден. Название можно ввести вручную.') }}</small>
          <small v-else-if="partyStatus === 'error'" class="field-error" role="status">{{ tx('Не удалось выполнить поиск. Название можно ввести вручную.') }}</small>
          <span v-if="partyMatches.length" class="actions" role="group" :aria-label="tx('Найденные контрагенты')">
            <button v-for="party in partyMatches" :key="party.id" type="button" class="secondary tiny" @click="chooseParty(party)">{{ party.name }} · {{ party.inn }}</button>
          </span>
        </label>
        <label>{{ tx('Контрагент') }}<input v-model="form.counterparty" minlength="2" maxlength="160" required @input="manualPartyChanged"></label>
        <label>{{ tx('Приоритет') }}<select v-model="form.priority" required><option v-for="(label, k) in PRIORITY_TERMS" :key="k" :value="k">{{ tx(label) }}</option></select></label>
        <label>{{ tx('Плановая дата оплаты') }}<input v-model="form.date" type="date" :min="earliest" required aria-describedby="rq-date-hint">
          <small id="rq-date-hint" class="sub">{{ tx('Ближайшая дата оплаты: {date}.', {date: earliestLabel}) }} <span v-if="form.priority !== 'urgent'">{{ tx('Выходные и праздники пропускаются по рабочему календарю.') }}</span><span v-else>{{ tx('Для срочной заявки дата — сегодня, включая выходной.') }}</span></small></label>
        <label class="wide">{{ tx('Назначение платежа') }}<textarea v-model="form.purpose" minlength="5" maxlength="3000" required></textarea></label>
        <label v-if="needsReason" class="wide">{{ tx('Причина изменения') }}<textarea v-model="form.reason" minlength="10" maxlength="1000" required></textarea></label>
      </div>

      <section v-if="card && !batchFunding" class="budget-check" :class="card.status" aria-live="polite">
        <strong>{{ tx('Бюджет статьи · {period}', {period: periodLabel(card.period)}) }}</strong>
        <p v-if="card.error">{{ tx(card.error) }}</p>
        <dl v-else-if="card.budget_set" class="budget-grid">
          <template v-for="[label, value] in budgetRows(card)" :key="label"><dt>{{ label }}</dt><dd><b>{{ money(value) }}</b> {{ card.currency }}</dd></template>
        </dl>
        <p v-if="!card.error && budgetNote(card)" class="sub">{{ budgetNote(card) }}</p>
      </section>

      <section class="request-documents-placeholder" aria-labelledby="rq-docs-title">
        <strong id="rq-docs-title">{{ tx('Документы к заявке') }}</strong>
        <p>{{ form.channel === 'cash' ? tx('Касса: обязателен только индент. Договор и прочие документы — при наличии.') : form.channel === 'card' ? tx('Корпоративная карта: обязателен только индент. Чеки и закрывающие документы прикладываются после оплаты.') : tx('Банк: обязательны индент и договор или счёт. Прочие документы — при наличии.') }} {{ tx('PDF, PNG, JPEG, DOCX или XLSX, до 10 МБ на файл.') }}</p>
        <div class="request-document-grid">
          <div v-for="(label, kind) in DOC_KINDS" :key="kind" class="request-document-slot">
            <b>{{ tx(label) }} <span v-if="required.includes(kind)" class="required-mark" :aria-label="tx('обязательно')">*</span><small v-else class="sub"> · {{ tx('Необязательно') }}</small></b>
            <span v-for="doc in savedOf(kind)" :key="doc.id" class="saved-file">
              <a :href="companyUrl(doc.url)">{{ doc.filename }}</a><small>{{ tx('версия {n}', {n: doc.version}) }}{{ replacing(kind) ? ' · ' + tx('будет заменён') : '' }}</small>
              <button v-if="canRemoveSaved" type="button" class="ghost tiny" :disabled="saving" @click="removeSaved(doc)">{{ tx('Убрать') }}</button>
            </span>
            <span v-for="f in pendingOf(kind)" :key="f.key" class="pending-file">{{ f.name }}<small>{{ tx('{size} · не загружен', {size: fileSize(f.size)}) }}</small>
              <button type="button" class="ghost tiny" :disabled="saving" @click="removePending(f)">{{ tx('Убрать') }}</button></span>
            <label class="button secondary tiny file-btn">{{ pickLabel(kind) }}<input type="file" :accept="DOC_ACCEPT" :multiple="kind === 'other'" :disabled="saving || !!blocked" @change="choose(kind, $event)"></label>
          </div>
        </div>
      </section>

      <p v-if="notice" class="notice" role="status">{{ tx(notice) }}</p>
      <p v-if="error" class="error" role="alert">{{ tx(error) }}</p>
      <p v-if="blocked === 'company_changed'" class="error" role="alert">{{ tx('Компания изменилась. Закройте форму и откройте новую заявку.') }}</p>
      <p v-if="saving && step" class="sub" role="status">{{ tx(STEPS[step]) }}</p>
      <div class="form-actions">
        <button type="button" class="secondary" :disabled="saving" @click="close">{{ blocked ? tx('Закрыть') : tx('Отмена') }}</button>
        <button v-if="blocked && blocked !== 'company_changed'" type="button" @click="emit('open-card', state.id)">{{ tx('Открыть карточку заявки') }}</button>
        <template v-else-if="sentMode">
          <button type="submit" data-send="1" :disabled="saving || !accountOptions.length || !!fundingProblem || !!cardProblem" @click="sendIntent = true">{{ saving ? tx('Сохраняем…') : tx('Сохранить изменения') }}</button>
        </template>
        <template v-else>
          <button type="submit" class="secondary" data-send="0" :disabled="saving || !accountOptions.length || !!fundingProblem || !!cardProblem" @click="sendIntent = false">{{ tx('Сохранить черновик') }}</button>
          <button type="submit" data-send="1" :disabled="saving || !accountOptions.length || !!fundingProblem || !!cardProblem" @click="sendIntent = true" :aria-describedby="missing.length ? 'rq-missing' : undefined">{{ saving ? tx('Сохраняем…') : tx('Отправить на согласование') }}</button>
        </template>
      </div>
      <p v-if="!blocked && missing.length" id="rq-missing" class="sub rq-missing">{{ tx('Для отправки не хватает: {list}.', {list: missing.map(k => tx(DOC_KINDS[k])).join(', ')}) }}</p>
    </form>
  </div>
</template>

<style scoped>
.cash-funding-editor{padding:14px;background:var(--primary-soft);border:1px solid var(--line);border-radius:12px;min-width:0}
.cash-funding-editor .notice{margin:12px 0 8px}.cash-funding-editor .sub{display:block}
.treasury-card-editor{padding:14px;background:var(--primary-soft);border:1px solid var(--line);border-radius:12px;min-width:0}
.treasury-card-editor .notice,.treasury-card-editor .warning{margin:12px 0 8px}.treasury-card-editor .sub{display:block}
.treasury-card-editor input[readonly]{background:var(--surface);font-weight:800}
</style>
