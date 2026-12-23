<script setup>
// Bank statement data stays separate from the existing cash ledger until the
// server has validated the source and the operator confirms the account.
import {ref, shallowRef, computed, watch, nextTick, onMounted, onUnmounted} from 'vue';
import {tx, N_} from './i18n/index.js';
import {statementSizeError} from './bankStatementFile.js';
import {toCents, formatCents, formatShortDate} from './overview/format.js';
import BankStatementHistory from './BankStatementHistory.vue';
import BankStatementIncome from './BankStatementIncome.vue';
import BankStatementExpenses from './BankStatementExpenses.vue';
import SavedBankStatements from './SavedBankStatements.vue';
import BankDraftSelection from './BankDraftSelection.vue';
import BankPaymentDate from './BankPaymentDate.vue';
import BankStatementPostingSummary from './BankStatementPostingSummary.vue';
import BankStatementResolution from './BankStatementResolution.vue';
import BankStatementCategoryRules from './BankStatementCategoryRules.vue';
import BankStatementRequestLinks from './BankStatementRequestLinks.vue';
import BankOperationsMove from './BankOperationsMove.vue';
import StatementPaidRequests from './requests/StatementPaidRequests.vue';
import {statementCategoryName} from './cashflow/statementCategory.js';
import CashFundingBankCaption from './CashFundingBankCaption.vue';

const props = defineProps({
  api: {type: Function, required: true},
  companyId: {type: Number, required: true},
  activeCurrency: {type: String, default: ''},
  accounts: {type: Array, default: () => []},
  categories: {type: Array, default: () => []},
  canImport: {type: Boolean, default: false},
  canReview: {type: Boolean, default: false},
  canLinkExistingBankFacts: {type: Boolean, default: false},
  canPost: {type: Boolean, default: false},
  canManageFee: {type: Boolean, default: false},
  canAllocate: {type: Boolean, default: false},
  canDeleteStatements: {type: Boolean, default: false},
  canResolveExceptions: {type: Boolean, default: false},
  canViewCashFlow: {type: Boolean, default: false},
  canViewHistory: {type: Boolean, default: false},
  canMoveOperations: {type: Boolean, default: false},
});
const emit = defineEmits(['changed','cash-flow','draft-change']);
const canLinkExisting = computed(() => props.canReview || props.canLinkExistingBankFacts);
const accountId = ref(''), currency = ref(''), preview = ref(null), busy = ref(false), error = ref(''), notice = ref('');
const reviews = ref([]), reviewError = ref('');
const reviewActions = ref({}), matchActions = ref({}), duplicateActions = ref({}), transferActions = ref({}), reviewBusy = ref(null);
const feeCategoryId = ref(''), unallocated = ref([]), allocationActions = ref({}), allocationBusy = ref(null), allocationError = ref(''), allocationLoaded = ref(false);
const outgoingUnallocated = ref([]), outgoingActions = ref({}), outgoingBusy = ref(null), outgoingError = ref(''), outgoingLoaded = ref(false);
const oldBatches = ref([]), oldBatchesLoaded = ref(false), selectedOldBatch = ref(''), reprocessPreview = ref(null), reprocessBusy = ref(false), reprocessError = ref(''), reprocessNotice = ref('');
const adminBatches = ref([]), adminLoaded = ref(false), adminBusy = ref(false), adminError = ref(''), adminNotice = ref('');
const deleteBatchId = ref(null), deletePreview = ref(null), deleteReason = ref(''), deleteConfirmed = ref(false), deleteUncertain = ref(false);
const feeSettingsError = ref('');
const reviewsLoaded = ref(false), uncertain = ref(false), fileInput = ref(null), pendingFile = ref(null);
const draftInput = ref(null), stagedFile = shallowRef(null);
const uploadLocked = computed(() => busy.value || reprocessBusy.value || extendBusy.value
  || reviewBusy.value !== null || uncertain.value || !uploadAccounts.value.length);
watch(() => [props.companyId, props.activeCurrency, props.canImport], () => {
  stagedFile.value = null;
  pendingFile.value = null;
}, {flush:'sync'});
const savedRefresh = ref(0);
const postingResult = ref(null), reprocessResult = ref(null);
// 2.50.0: the checkbox only confirms the account of THIS draft. Any other draft, a new check (token) or account
// asks for the confirmation again; posting itself is the separate button «Провести выписку».
const accountConfirmed = ref(false);
watch(() => [preview.value?.id, preview.value?.preview_token, preview.value?.account?.id], () => { accountConfirmed.value = false; }, {flush:'sync'});
watch(() => [preview.value, preview.value?.preview_token], () => {
  const draft = preview.value;
  emit('draft-change', draft ? {id:draft.id, account:draft.account, companyId:props.companyId, token:draft.preview_token} : null);
}, {flush:'sync'});
const bankAccounts = computed(() => props.accounts.filter(a => a.kind === 'bank' && !a.archived));
const uploadAccounts = computed(() => bankAccounts.value.filter(a => !a.hidden_from_list && (!props.activeCurrency || a.currency === props.activeCurrency)));
const unreconciledAccounts = computed(() => bankAccounts.value.filter(a => Number(a.unreconciled_statements || 0) > 0));
// 2.45.0: marked statements that are posted completely and wait only for lines of earlier statements.
const waitingOnly = a => Math.min(Math.max(Number(a.unreconciled_statements || 0) - 1, 0), Number(a.unreconciled_earlier_only || 0));
const account = computed(() => bankAccounts.value.find(a => String(a.id) === String(accountId.value)));
const validSelection = computed(() => !!account.value && !!currency.value && account.value.currency === currency.value);
const rows = computed(() => Array.isArray(preview.value?.rows) ? preview.value.rows : []);
const incomeCategories = computed(() => props.categories.filter(c => c.type === 'income' && c.activity !== 'unclassified' && !c.retired));
const feeCategories = computed(() => props.categories.filter(c => c.type === 'outcome' && c.activity !== 'unclassified' && !c.retired));
const oldBatch = computed(() => oldBatches.value.find(item => String(item.id) === String(selectedOldBatch.value)));
const oldCurrency = computed(() => oldBatch.value?.currency || 'UZS');
const reprocessReadyCount = computed(() => {
  const count = reprocessPreview.value?.posting_summary?.ready?.count;
  return Number.isInteger(count) && count >= 0 ? count : null;
});
const newLinkStatuses = new Set(['income_matched_candidate','fee_existing','interest_existing','other_matched_candidate','cash_funding_candidate']);
const reprocessNewLinkCount = computed(() => (reprocessPreview.value?.rows || []).filter(row => newLinkStatuses.has(row.status)).length);
const reprocessHasWork = computed(() => {
  return reprocessReadyCount.value === null || reprocessReadyCount.value > 0 || reprocessNewLinkCount.value > 0 || reprocessPreview.value?.full_reconciliation === true;
});
const reprocessActionLabel = computed(() => {
  if (reprocessReadyCount.value > 0) return tx('Провести проверенные строки ({count})',{count:reprocessReadyCount.value});
  if (reprocessNewLinkCount.value > 0) return tx('Связать проверенные строки ({count})',{count:reprocessNewLinkCount.value});
  if (reprocessPreview.value?.full_reconciliation === true) return tx('Завершить сверку');
  return tx('Провести проверенные строки ({count})',{count:reprocessReadyCount.value ?? 0});
});
const feeId = () => feeCategoryId.value ? Number(feeCategoryId.value) : null;
const count = status => rows.value.filter(row => row.status === status).length;
const postingSummary = computed(() => preview.value?.posting_summary);
const hasSummaryCounts = computed(() => ['ready','linked','pending'].every(key => {
  const count = postingSummary.value?.[key]?.count;
  return Number.isInteger(count) && count >= 0;
}));
const ready = computed(() => {
  const draft = preview.value, summary = postingSummary.value;
  if (!props.canImport || !props.canPost || uncertain.value || !validSelection.value || !hasSummaryCounts.value || summary.partial_allowed !== true) return false;
  if (draft.opening_matches === false || summary.closing_matches === false) return false;
  return draft.status === 'preview' && !!draft.id && !!draft.preview_token && typeof draft.full_reconciliation === 'boolean'
    && String(draft.account?.id) === String(accountId.value) && draft.account?.currency === currency.value && !!draft.statement?.account_number
    && draft.statement.ready === true && draft.statement.balance_matches === true && draft.statement.declared_totals_match !== false
    && (summary.ready.count > 0 || summary.linked.count > 0 || draft.full_reconciliation || summary.pending.count > 0);
});
// 2.45.0: a statement in which every line waits can be confirmed too — only a confirmed statement lets the next one
// be checked against the bank (its waiting lines then explain the next opening).
const nothingToPost = computed(() => ready.value && postingSummary.value.ready.count === 0
  && postingSummary.value.linked.count === 0 && preview.value?.full_reconciliation !== true);
// 2.45.0: every line of this statement is handled; only lines of EARLIER statements still wait (the difference
// they explain is carried), so the account is not reconciled yet for a reason outside this statement.
const carriedOnly = result => result?.full_reconciliation === false && (result.review ?? 0) === 0
  && result.posting_summary?.pending?.count === 0 && Number(result.posting_summary?.carried ?? 0) !== 0;
// 2.44.0: the rows the program cannot name are posted «На разбор» (the article «Не распределено»).
const suspenseReady = computed(() => rows.value.filter(row => row.posting_state === 'ready'
  && ['unclassified', 'unclassified_out'].includes(row.category_source)).length);
const money = (value, cur = currency.value) => formatCents(toCents(value), cur || 'UZS');
const labels = Object.freeze({
  auto_pay_candidate: N_('Точное совпадение с заявкой'),
  auto_paid: N_('Заявка оплачена'),
  paid_match: N_('Оплата уже внесена на сайте'),
  manual_paid: N_('Заявка оплачена после проверки'),
  manual_match: N_('Связано с оплатой после проверки'),
  manual_transfer_match: N_('Связано с переводом'),
  other_matched_candidate: N_('Найдена существующая операция'),
  other_matched: N_('Связано с существующей операцией'),
  income_candidate: N_('Поступление будет проведено'),
  income_matched_candidate: N_('Существующее поступление будет связано'),
  auto_income_posted: N_('Поступление проведено'),
  income_matched: N_('Поступление связано с операцией'),
  outgoing_candidate: N_('Списание будет проведено'),
  auto_outgoing_posted: N_('Списание проведено'),
  fee_candidate: N_('Комиссия будет проведена'),
  fee_existing: N_('Существующая комиссия будет связана'),
  auto_fee_posted: N_('Комиссия проведена'),
  fee_matched: N_('Комиссия связана с операцией'),
  interest_candidate: N_('Проценты по кредиту будут проведены'),
  interest_existing: N_('Существующие проценты по кредиту будут связаны'),
  auto_interest_posted: N_('Проценты по кредиту проведены'),
  interest_matched: N_('Проценты по кредиту связаны с операцией'),
  historical_transfer_posted: N_('Выполненный перевод учтён'),
  historical_request_paid: N_('Историческая оплата учтена'),
  manual_distinct_income: N_('Отдельное поступление учтено'),
  cash_funding_matched: N_('Снятие наличных учтено'),
  cash_funding_candidate: N_('Связать со снятием наличных'),
  reviewed: N_('Проверено бухгалтером'),
  review: N_('Нужна проверка бухгалтера'),
  duplicate: N_('Повтор связан с ранее проведённой операцией'),
  ambiguous_duplicate: N_('Возможный повтор — нужна проверка'),
});
const label = value => tx(labels[value] || N_('Нужна проверка бухгалтера'));
const pendingFullReconciliation = new Set(['income_candidate','income_matched_candidate','outgoing_candidate','fee_candidate','fee_existing','interest_candidate','interest_existing','other_matched_candidate','cash_funding_candidate']);
const rowLabel = (row, fullReconciliation) => {
  if (row.posting_state === 'pending' || (!row.posting_state && fullReconciliation !== true && pendingFullReconciliation.has(row.status))) return tx('Остаётся на проверке');
  if (row.installment) return toCents(row.installment.remaining) === 0
    ? tx('Заявка {number} закроется',{number:row.installment.number})
    : tx('Часть оплаты {number}',{number:row.installment.number}) + ' · ' + tx('Осталось оплатить') + ' ' + money(row.installment.remaining,'UZS') + ' UZS';
  return label(row.status);
};
const pendingRows = computed(() => rows.value.filter(row => row.posting_state
  ? row.posting_state === 'pending'
  : ['review', 'ambiguous_duplicate'].includes(row.status) || (preview.value?.full_reconciliation !== true && pendingFullReconciliation.has(row.status))));
const pendingOnly = ref(false);
watch(preview, () => { pendingOnly.value = false; });
async function showPendingRows() {
  pendingOnly.value = true;
  await nextTick();
  if (draftRowsPanel.value) {
    draftRowsPanel.value.open = true;
    draftRowsPanel.value.querySelector('summary')?.focus();
  }
}
const selectedTransfer = row => {const action = transferActions.value[row.id]; return action?.items.find(item => String(item.ledger_id) === String(action.selected));};
const resetSelectionConfirmation = (actions, row) => {const action = actions[row.id]; if (action) {action.confirm = false; action.note = '';}};
const candidateStatus = value => tx(value === 'approved' ? N_('Утверждена') : value === 'paid' ? N_('Оплачена') : N_('Не определено'));
const directionLabel = value => tx(value === 'in' ? N_('Поступление') : value === 'out' ? N_('Списание') : N_('Не определено'));
const unallocatedNames = new Set([N_('Не распределено — поступления из банка'), N_('Не распределено — списания из банка')]);
const categoryName = row => {const name = row.category_name || props.categories.find(c => c.id === row.category_id)?.name || ''; return unallocatedNames.has(name) ? tx(name) : statementCategoryName(name) || (['unclassified','unclassified_out'].includes(row.category_source) ? tx('Не распределено') : '');};
const categoryRuleLabel = row => {
  if(row.category_rule_status==='budget_fallback')return tx('Превышен бюджет статьи правила: факт учтён в «Не распределено».');
  if(row.category_source==='existing')return tx('Статья существующей операции');
  if(row.category_rule_budget_over===true)return tx('Лимит статьи по правилу превышен — сумма остаётся «Не распределено».');
  if(row.category_rule_status==='conflict')return tx('Совпавшие правила указывают разные статьи — требуется проверка.');
  if(row.category_rule_status==='invalid')return tx('Статья совпавшего правила недоступна — требуется проверка.');
  return row.category_source==='bank_rule'?tx('Статья определена правилом'):'';
};
const reviewErrorMessage = e => e?.status && e.message ? e.message : N_('Не удалось выполнить проверку. Обновите список и повторите.');
let generation = 0, reviewGeneration = 0, reviewOperation = 0, existingLinkGeneration = 0, allocationGeneration = 0, allocationOperation = 0, outgoingGeneration = 0, outgoingOperation = 0, batchGeneration = 0, settingsGeneration = 0, reprocessGeneration = 0, feeTouched = false;
let adminGeneration = 0, resumeGeneration = 0, applyingResumeSelection = false, feeSettingsPending = Promise.resolve();

function invalidate() {
  generation += 1;
  stagedFile.value = null;
  preview.value = null;
  pendingFile.value = null;
  postingResult.value = null;
  error.value = ''; notice.value = ''; uncertain.value = false; busy.value = false;
}
function categoryRulesChanged(){
  invalidate();savedRefresh.value+=1;reprocessGeneration+=1;reprocessBusy.value=false;reprocessPreview.value=null;reprocessResult.value=null;reprocessError.value='';reprocessNotice.value='';
  notice.value=tx('Правила статей обновлены. Откройте проверку выписки заново перед подтверждением.');
}
// 2.44.0: after a confirmation the parent reloads the account list (it is briefly empty), which used to wipe the
// result the accountant has just received. The result stays until the list is back; a later change of the account,
// currency or fee article by the person clears it as before.
let resultHold = false;
watch(() => [accountId.value, currency.value, feeCategoryId.value], () => {
  if (resultHold && !preview.value) return;
  if (!applyingResumeSelection) {
    const savedAccount = preview.value?.account;
    const lost = savedAccount && !bankAccounts.value.some(a => String(a.id) === String(savedAccount.id) && a.currency === savedAccount.currency);
    invalidate();
    if (lost) {
      resumeGeneration += 1;
      error.value = tx('Счёт сохранённой выписки недоступен. Обновите список счетов и проверьте доступ.');
    }
  }
  reprocessGeneration += 1; reprocessBusy.value = false; reprocessPreview.value = null; reprocessResult.value = null; reprocessError.value = ''; reprocessNotice.value = '';
});
watch(() => props.companyId, () => { resumeGeneration += 1; invalidate(); reviewGeneration += 1; reviewOperation += 1; allocationGeneration += 1; allocationOperation += 1; outgoingGeneration += 1; outgoingOperation += 1; batchGeneration += 1; settingsGeneration += 1; reprocessGeneration += 1; feeTouched = false; feeSettingsError.value = ''; reviewBusy.value = allocationBusy.value = outgoingBusy.value = null; reprocessBusy.value = false; reviewActions.value = {}; matchActions.value = {}; duplicateActions.value = {}; transferActions.value = {}; allocationActions.value = {}; outgoingActions.value = {}; accountId.value = currency.value = feeCategoryId.value = selectedOldBatch.value = ''; reviews.value = []; unallocated.value = []; outgoingUnallocated.value = []; oldBatches.value = []; reprocessPreview.value = null; reviewsLoaded.value = allocationLoaded.value = outgoingLoaded.value = oldBatchesLoaded.value = false; loadReviews(); loadUnallocated(); loadUnallocatedOutgoing(); loadOldBatches(); feeSettingsPending = loadFeeSettings(); });
watch(() => props.canImport, () => {resumeGeneration += 1; invalidate();});
let heldAccount = '';
watch([() => props.companyId, bankAccounts], () => {
  if (resultHold && bankAccounts.value.length) {
    // The reloaded list is here: the account of the shown result is selected again and the hold ends.
    if (bankAccounts.value.some(a => String(a.id) === heldAccount)) accountId.value = heldAccount;
    nextTick(() => { resultHold = false; });
  }
  if (!account.value) accountId.value = bankAccounts.value.length === 1 ? String(bankAccounts.value[0].id) : '';
}, {immediate:true});
function holdResult() {
  resultHold = true; heldAccount = String(accountId.value || '');
  setTimeout(() => { resultHold = false; }, 15000);  // never forever, also when the reload fails
}
watch(account, selected => { currency.value = selected?.currency || ''; }, {immediate:true, flush:'sync'});
watch(canLinkExisting, () => {existingLinkGeneration += 1; duplicateActions.value = {}; transferActions.value = {};});
// Permissions may change without remounting the component. Discard any signed
// preview as soon as access changes, and reload eligible batches when restored.
watch(() => props.canPost, allowed => {
  resumeGeneration += 1; invalidate();
  batchGeneration += 1; reprocessGeneration += 1; reprocessBusy.value = false;
  oldBatches.value = []; oldBatchesLoaded.value = false; selectedOldBatch.value = '';
  reprocessPreview.value = null; reprocessResult.value = null; reprocessError.value = ''; reprocessNotice.value = '';
  if (allowed) loadOldBatches();
});

watch(() => [props.companyId, props.canDeleteStatements], () => {
  adminGeneration += 1; adminBusy.value = false; adminBatches.value = []; adminLoaded.value = false;
  adminError.value = ''; adminNotice.value = ''; deleteBatchId.value = null; deletePreview.value = null;
  deleteReason.value = ''; deleteConfirmed.value = false; deleteUncertain.value = false;
  if (props.canDeleteStatements && props.companyId) loadAdminBatches();
});

async function loadAdminBatches() {
  if (!props.canDeleteStatements || !props.companyId || adminBusy.value) return;
  const current = ++adminGeneration;
  try {
    const result = await props.api('/api/bank-statements/admin/batches');
    if (current !== adminGeneration) return;
    adminBatches.value = Array.isArray(result.items) ? result.items : [];
    adminLoaded.value = true; adminError.value = ''; deleteUncertain.value = false;
    deleteBatchId.value = null; deletePreview.value = null; deleteReason.value = ''; deleteConfirmed.value = false;
  } catch (e) {if (current === adminGeneration) {adminLoaded.value = false; adminError.value = e.message || tx('Не удалось загрузить список выписок.');}}
}

async function selectDeleteBatch(batch) {
  if (!props.canDeleteStatements || adminBusy.value || deleteUncertain.value || !adminBatches.value.some(item => item.id === batch.id)) return;
  const current = adminGeneration, company = props.companyId;
  deleteBatchId.value = null; deletePreview.value = null; deleteReason.value = ''; deleteConfirmed.value = false; adminError.value = ''; adminNotice.value = ''; adminBusy.value = true;
  try {
    const result = await props.api(`/api/bank-statements/${encodeURIComponent(batch.id)}/delete-preview`);
    if (current !== adminGeneration || props.companyId !== company || !props.canDeleteStatements) return;
    if (result?.id !== batch.id || !result.delete_token) throw new Error(tx('Выписка изменилась. Обновите список и повторите.'));
    deletePreview.value = result; deleteBatchId.value = batch.id;
  } catch (e) {if (current === adminGeneration && props.companyId === company) adminError.value = e.message || tx('Не удалось проверить выписку перед удалением.');}
  finally {if (current === adminGeneration) adminBusy.value = false;}
}

async function deleteStatement() {
  const batch = deletePreview.value;
  if (batch?.id !== deleteBatchId.value) return;
  if (!props.canDeleteStatements || adminBusy.value || deleteUncertain.value || !batch?.delete_token || !deleteConfirmed.value || deleteReason.value.trim().length < 10) return;
  const current = adminGeneration, company = props.companyId;
  adminBusy.value = true; adminError.value = ''; adminNotice.value = '';
  try {
    await props.api(`/api/bank-statements/${encodeURIComponent(batch.id)}/delete`, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({confirm: true, reason: deleteReason.value.trim(), expected: batch.delete_token}),
    });
    if (current !== adminGeneration || props.companyId !== company) return;
    adminBusy.value = false; adminNotice.value = tx('Выписка удалена, её операции отменены.');
    savedRefresh.value += 1;
    if (preview.value?.id === batch.id) invalidate();
    await Promise.all([loadAdminBatches(), loadReviews(), loadUnallocated(), loadUnallocatedOutgoing(), loadOldBatches()]);
    if (props.companyId === company && props.canDeleteStatements) emit('changed');
  } catch (e) {
    if (current !== adminGeneration || props.companyId !== company) return;
    if (!e?.status || e.status >= 500) {deleteUncertain.value = true; adminError.value = tx('Ответ об удалении не получен. Обновите список, прежде чем повторить действие.');}
    else adminError.value = e.message || tx('Не удалось удалить выписку.');
  } finally {if (current === adminGeneration) adminBusy.value = false;}
}

const driveFile = ref(null), driveError = ref(false);
let driveGeneration = 0;
watch(() => [props.companyId, props.canImport], () => {
  driveGeneration++;
  driveFile.value = null;
  driveError.value = false;
});
onUnmounted(() => { driveGeneration++; });
async function findDriveStatement() {
  if (!props.canImport) return;
  const n = ++driveGeneration, company = props.companyId;
  try {
    const result = await props.api('/api/bank-statements/drive/next');
    if (n !== driveGeneration || company !== props.companyId || !props.canImport) return;
    driveFile.value = result?.statement || null;
  } catch {
    if (n === driveGeneration && company === props.companyId) driveError.value = true;
  }
}
async function loadFeeSettings() {
  if (!props.canImport && !props.canPost) return;
  const current = ++settingsGeneration;
  try {
    const result = await props.api('/api/bank-statements/settings');
    if (current !== settingsGeneration || feeTouched) return;
    if (result.drive_enabled === true) void findDriveStatement();
    const id = result.fee_category_id;
    if (id == null) {feeCategoryId.value = ''; feeSettingsError.value = ''; return;}
    if (!feeCategories.value.some(c => String(c.id) === String(id))) {
      feeCategoryId.value = ''; feeSettingsError.value = tx('Сохранённая статья комиссии недоступна. Выберите действующую статью.'); return;
    }
    feeCategoryId.value = String(id); feeSettingsError.value = '';
  } catch (e) {if (current === settingsGeneration && !feeTouched) feeSettingsError.value = tx('Не удалось загрузить сохранённую статью комиссии.');}
}

async function loadUnallocated() {
  if (!props.canAllocate) return;
  const current = ++allocationGeneration;
  try {
    const result = await props.api('/api/bank-statements/income-unallocated');
    if (current !== allocationGeneration) return;
    unallocated.value = Array.isArray(result.items) ? result.items : [];
    allocationLoaded.value = true; allocationError.value = '';
  } catch (e) {if (current === allocationGeneration) {allocationLoaded.value = false; allocationError.value = e.message || 'error';}}
}
async function assignIncome(row) {
  const action = allocationActions.value[row.id] || {};
  if (!props.canAllocate || allocationBusy.value !== null || !row.edit_token || String(row.category_id) === String(action.categoryId) || !incomeCategories.value.some(c => String(c.id) === String(action.categoryId)) || (action.reason || '').trim().length < 10) return;
  const current = allocationGeneration, company = props.companyId, operation = ++allocationOperation;
  allocationBusy.value = row.id; allocationError.value = '';
  try {
    await props.api(`/api/bank-statements/lines/${encodeURIComponent(row.id)}/income-category`, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({category_id: Number(action.categoryId), edit_token: row.edit_token, reason: action.reason.trim()}),
    });
    if (current !== allocationGeneration) return;
    delete allocationActions.value[row.id]; await loadUnallocated(); if (props.companyId === company) emit('changed');
  } catch (e) {if (current === allocationGeneration) allocationError.value = e.message || 'error';}
  finally {if (operation === allocationOperation) allocationBusy.value = null;}
}

async function loadUnallocatedOutgoing() {
  if (!props.canAllocate) return;
  const current = ++outgoingGeneration;
  try {
    const result = await props.api('/api/bank-statements/outgoing-unallocated');
    if (current !== outgoingGeneration) return;
    outgoingUnallocated.value = Array.isArray(result.items) ? result.items : [];
    outgoingLoaded.value = true; outgoingError.value = '';
  } catch (e) {if (current === outgoingGeneration) {outgoingLoaded.value = false; outgoingError.value = e.message || 'error';}}
}
async function assignOutgoing(row) {
  const action = outgoingActions.value[row.id] || {};
  if (!props.canAllocate || outgoingBusy.value !== null || !row.edit_token || String(row.category_id) === String(action.categoryId) || !feeCategories.value.some(c => String(c.id) === String(action.categoryId)) || (action.reason || '').trim().length < 10) return;
  const current = outgoingGeneration, company = props.companyId, operation = ++outgoingOperation;
  outgoingBusy.value = row.id; outgoingError.value = '';
  try {
    await props.api(`/api/bank-statements/lines/${encodeURIComponent(row.id)}/outgoing-category`, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({category_id: Number(action.categoryId), edit_token: row.edit_token, reason: action.reason.trim()}),
    });
    if (current !== outgoingGeneration) return;
    delete outgoingActions.value[row.id]; await loadUnallocatedOutgoing(); if (props.companyId === company) emit('changed');
  } catch (e) {if (current === outgoingGeneration) outgoingError.value = e.message || 'error';}
  finally {if (operation === outgoingOperation) outgoingBusy.value = null;}
}

// 2.44.0: the automatic «Не распределено» row is cancelled and the line waits on review again, so that the existing
// tools can link it to the operation a person recorded by hand (a transfer, a conversion, a payment).
const releaseArmed = ref(null);
async function releaseLine(row, kind) {
  const incoming = kind === 'in';
  const actions = incoming ? allocationActions : outgoingActions, busyRef = incoming ? allocationBusy : outgoingBusy;
  const errorRef = incoming ? allocationError : outgoingError;
  const reason = (actions.value[row.id]?.reason || '').trim();
  if (!props.canAllocate || busyRef.value !== null || !row.edit_token || !row.can_release || reason.length < 10) return;
  // The return cancels a posted row: the first press only asks, the second one on the same line confirms.
  if (releaseArmed.value !== row.id) { releaseArmed.value = row.id; return; }
  releaseArmed.value = null;
  const company = props.companyId;
  busyRef.value = row.id; errorRef.value = '';
  try {
    await props.api(`/api/bank-statements/lines/${encodeURIComponent(row.id)}/suspense/release`, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({edit_token: row.edit_token, reason, confirm: true}),
    });
    delete actions.value[row.id];
    busyRef.value = null;
    // The line is on review again: it appears among «Операции для проверки бухгалтера» and in the recheck list.
    await Promise.all([incoming ? loadUnallocated() : loadUnallocatedOutgoing(), loadReviews(), loadOldBatches()]);
    if (props.companyId === company) emit('changed');
  } catch (e) {errorRef.value = e.message || 'error';}
  finally {if (busyRef.value === row.id) busyRef.value = null;}
}

async function loadOldBatches() {
  if (!props.canPost) return;
  const current = ++batchGeneration;
  try {
    const result = await props.api('/api/bank-statements/reprocess/batches');
    if (current !== batchGeneration) return;
    oldBatches.value = Array.isArray(result.items) ? result.items : [];
    oldBatchesLoaded.value = true;
  } catch (e) {if (current === batchGeneration) {oldBatchesLoaded.value = false; reprocessError.value = e.message || 'error';}}
}
const reprocessPanel = ref(null);
async function openBlockedStatement(batch) {
  const company = props.companyId;
  selectedOldBatch.value = String(batch.id);
  await nextTick();
  if (company !== props.companyId || !props.canPost || !reprocessPanel.value) return;
  moreTools.value.open = true;
  reprocessPanel.value.open = true;
  reprocessPanel.value.scrollIntoView?.({block: 'start'});
  await previewOldBatch();
}
async function previewOldBatch() {
  const batch = oldBatches.value.find(item => String(item.id) === String(selectedOldBatch.value));
  if (!props.canPost || busy.value || reprocessBusy.value || !batch) return;
  const current = ++reprocessGeneration, chosenFee = feeId(); feeTouched = true;
  reprocessPreview.value = null; reprocessResult.value = null; reprocessError.value = ''; reprocessNotice.value = ''; reprocessBusy.value = true;
  try {
    const result = await props.api(`/api/bank-statements/${encodeURIComponent(batch.id)}/reprocess/preview`, {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({fee_category_id: chosenFee}),
    });
    if (current !== reprocessGeneration) return;
    if (String(result.batch_id) !== String(batch.id) || typeof result.full_reconciliation !== 'boolean') throw new Error(N_('Выбранная выписка изменилась. Повторите проверку.'));
    reprocessPreview.value = result;
  } catch (e) {if (current === reprocessGeneration) reprocessError.value = e.message || 'error';}
  finally {if (current === reprocessGeneration) reprocessBusy.value = false;}
}
async function commitOldBatch() {
  const data = reprocessPreview.value, batch = oldBatches.value.find(item => String(item.id) === String(selectedOldBatch.value));
  if (!props.canPost || busy.value || reprocessBusy.value || !reprocessHasWork.value || !batch || !data?.preview_token || typeof data.full_reconciliation !== 'boolean' || String(data.batch_id) !== String(batch.id)) return;
  const current = reprocessGeneration, company = props.companyId;
  reprocessBusy.value = true; reprocessError.value = ''; reprocessNotice.value = '';
  try {
    const result = await props.api(`/api/bank-statements/${encodeURIComponent(batch.id)}/reprocess/commit`, {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({fee_category_id: feeId(), preview_token: data.preview_token, confirm: true}),
    });
    if (current !== reprocessGeneration) return;
    reprocessPreview.value = null;
    reprocessResult.value = {...result, currency:oldCurrency.value}; savedRefresh.value += 1;
    reprocessNotice.value = tx('Повторная проверка завершена. Проведено: {posted}; связано: {linked}; на проверке: {review}.', {posted: result.posted ?? 0, linked: result.linked ?? 0, review: result.review ?? 0});
    if (result.suspense?.count > 0) reprocessNotice.value += ' ' + tx('В выписке «На разбор»: {count}. Укажите, что это, в списках «Поступления без статьи» и «Списания без статьи».', {count: result.suspense.count});
    if (carriedOnly(result)) reprocessNotice.value += ' ' + tx('Все строки этой выписки обработаны. Счёт сверится с банком, когда разберут строки прошлых выписок, которые ждут проверки.');
    else if (result.full_reconciliation === false) reprocessNotice.value += ' ' + tx('Проверенные строки обработаны. Спорные строки остаются на проверке; полная сверка счёта не завершена.');
    else if (result.full_reconciliation !== true) reprocessNotice.value += ' ' + tx('Результат полной сверки не подтверждён. Обновите данные перед повторной обработкой.');
    await Promise.all([loadReviews(), loadUnallocated(), loadUnallocatedOutgoing(), loadOldBatches()]); if (props.companyId === company) { holdResult(); emit('changed'); }
  } catch (e) {if (current === reprocessGeneration) {reprocessPreview.value = null; reprocessError.value = (e.status == null || e.status >= 500) ? tx('Ответ о загрузке не получен. Обновите данные и проверьте результат перед повторной загрузкой.') : e.message || 'error';}}
  finally {if (current === reprocessGeneration) reprocessBusy.value = false;}
}

async function loadReviews() {
  const current = ++reviewGeneration;
  try {
    const result = await props.api('/api/bank-statements/reviews');
    if (current !== reviewGeneration) return;
    reviews.value = Array.isArray(result.items) ? result.items : [];
    reviewsLoaded.value = true; reviewError.value = '';
  } catch (e) {
    if (current === reviewGeneration) {reviewsLoaded.value = false; reviewError.value = reviewErrorMessage(e);}
  }
}
function resolutionWorking(row,active){
  if(active)reviewBusy.value=row.id;
  else if(reviewBusy.value===row.id)reviewBusy.value=null;
}
async function refreshResolution(changed=false,message=N_('Учёт банковского факта сохранён. Данные выписки и отчётов обновляются.')){
  const company=props.companyId;
  savedRefresh.value+=1;
  if(changed){
    invalidate();reprocessGeneration+=1;reprocessPreview.value=null;reprocessResult.value=null;reprocessNotice.value='';reprocessError.value='';reprocessBusy.value=false;
    notice.value=tx(message);
    emit('changed');
  }
  await Promise.all([loadReviews(),loadUnallocated(),loadUnallocatedOutgoing(),loadOldBatches()]);
  if(props.companyId!==company)return;
}
async function findCandidates(row, draft = false) {
  if (!(draft ? props.canPost : props.canReview) || reviewBusy.value !== null || row.status !== 'review' || row.direction !== 'out') return;
  const current = reviewGeneration, operation = ++reviewOperation;
  reviewBusy.value = row.id; reviewError.value = '';
  try {
    const result = await props.api(`/api/bank-statements/lines/${encodeURIComponent(row.id)}/candidates${draft ? "?draft=true" : ""}`);
    if (current !== reviewGeneration) return;
    matchActions.value[row.id] = {items: Array.isArray(result.items) ? result.items : [], selected: '', note: '', confirm: false};
  } catch (e) {if (current === reviewGeneration) reviewError.value = reviewErrorMessage(e);}
  finally {if (operation === reviewOperation) reviewBusy.value = null;}
}
async function matchRequest(row, draft = false) {
  const action = matchActions.value[row.id];
  const candidate = action?.items.find(item => String(item.id) === String(action.selected));
  if (!(draft ? props.canPost : props.canReview) || reviewBusy.value !== null || !candidate || !action.confirm || (action.note || '').trim().length < 10) return;
  const current = reviewGeneration, company = props.companyId, operation = ++reviewOperation;
  reviewBusy.value = row.id; reviewError.value = '';
  try {
    const result = await props.api(`/api/bank-statements/lines/${encodeURIComponent(row.id)}/match${draft ? "?draft=true" : ""}`, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({request_id: candidate.id, request_version: candidate.version, ...(draft ? {payment_date: candidate.date} : candidate.approved_after_bank ? {payment_date: row.date} : {}), confirm: true, note: action.note.trim()}),
    });
    if (current !== reviewGeneration) return;
    delete matchActions.value[row.id];
    if (draft) {
      if (preview.value?.rows.includes(row)) {
        Object.assign(row, result, {classification: 'paid:' + result.payment_date, reason: ''});
        preview.value.preview_token = null;
        notice.value = tx('Связь сохранена. Перед проведением откройте черновик заново.');
      }
      return;
    }
    await loadReviews();
    if (props.companyId === company) emit('changed');
  } catch (e) {if (current === reviewGeneration) reviewError.value = reviewErrorMessage(e);}
  finally {if (operation === reviewOperation) reviewBusy.value = null;}
}
async function findDuplicateCandidates(row) {
  if (!canLinkExisting.value || reviewBusy.value !== null || row.status !== 'ambiguous_duplicate') return;
  const current = reviewGeneration, correction = existingLinkGeneration, operation = ++reviewOperation;
  reviewBusy.value = row.id; reviewError.value = '';
  try {
    const result = await props.api(`/api/bank-statements/lines/${encodeURIComponent(row.id)}/duplicate-candidates`);
    if (current !== reviewGeneration || correction !== existingLinkGeneration || !canLinkExisting.value) return;
    duplicateActions.value[row.id] = {items: Array.isArray(result.items) ? result.items : [], selected: '', note: '', confirm: false};
  } catch (e) {if (current === reviewGeneration && correction === existingLinkGeneration && canLinkExisting.value) reviewError.value = reviewErrorMessage(e);}
  finally {if (operation === reviewOperation) reviewBusy.value = null;}
}
async function resolveDuplicate(row) {
  const action = duplicateActions.value[row.id];
  const candidate = action?.items.find(item => String(item.line_id) === String(action.selected));
  if (!canLinkExisting.value || row.status !== 'ambiguous_duplicate' || reviewBusy.value !== null || !candidate || !candidate.token || !candidate.ledger_id || !action.confirm || (action.note || '').trim().length < 10) return;
  const current = reviewGeneration, correction = existingLinkGeneration, company = props.companyId, operation = ++reviewOperation;
  reviewBusy.value = row.id; reviewError.value = '';
  try {
    await props.api(`/api/bank-statements/lines/${encodeURIComponent(row.id)}/duplicate-resolve`, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({prior_line_id: candidate.line_id, token: candidate.token, reason: action.note.trim(), confirm: true}),
    });
    if (current !== reviewGeneration || correction !== existingLinkGeneration || !canLinkExisting.value) return;
    delete duplicateActions.value[row.id]; await loadReviews(); if (props.companyId === company) emit('changed');
  } catch (e) {if (current === reviewGeneration && correction === existingLinkGeneration && canLinkExisting.value) {delete duplicateActions.value[row.id]; reviewError.value = reviewErrorMessage(e);}}
  finally {if (operation === reviewOperation) reviewBusy.value = null;}
}
async function findTransferCandidates(row) {
  if (!canLinkExisting.value || reviewBusy.value !== null || !['review', 'reviewed'].includes(row.status)) return;
  const current = reviewGeneration, correction = existingLinkGeneration, operation = ++reviewOperation;
  reviewBusy.value = row.id; reviewError.value = '';
  try {
    const result = await props.api(`/api/bank-statements/lines/${encodeURIComponent(row.id)}/transfer-candidates`);
    if (current !== reviewGeneration || correction !== existingLinkGeneration || !canLinkExisting.value) return;
    transferActions.value[row.id] = {items: Array.isArray(result.items) ? result.items : [], selected: '', note: '', confirm: false};
  } catch (e) {if (current === reviewGeneration && correction === existingLinkGeneration && canLinkExisting.value) reviewError.value = reviewErrorMessage(e);}
  finally {if (operation === reviewOperation) reviewBusy.value = null;}
}
async function linkTransfer(row) {
  const action = transferActions.value[row.id];
  const candidate = selectedTransfer(row);
  if (!canLinkExisting.value || !['review', 'reviewed'].includes(row.status) || reviewBusy.value !== null || !candidate?.ledger_id || !candidate.token || !action.confirm || (action.note || '').trim().length < 10) return;
  const current = reviewGeneration, correction = existingLinkGeneration, company = props.companyId, operation = ++reviewOperation;
  reviewBusy.value = row.id; reviewError.value = '';
  try {
    await props.api(`/api/bank-statements/lines/${encodeURIComponent(row.id)}/transfer-link`, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ledger_id: candidate.ledger_id, token: candidate.token, reason: action.note.trim(), confirm: true}),
    });
    if (current !== reviewGeneration || correction !== existingLinkGeneration || !canLinkExisting.value) return;
    delete transferActions.value[row.id]; await loadReviews(); if (props.companyId === company) emit('changed');
  } catch (e) {if (current === reviewGeneration && correction === existingLinkGeneration && canLinkExisting.value) {delete transferActions.value[row.id]; reviewError.value = reviewErrorMessage(e);}}
  finally {if (operation === reviewOperation) reviewBusy.value = null;}
}
async function saveReview(row) {
  if (!props.canReview || reviewBusy.value !== null) return;
  const action = reviewActions.value[row.id] || {};
  if (!action.classification) return;
  const current = reviewGeneration, company = props.companyId, operation = ++reviewOperation;
  reviewBusy.value = row.id; reviewError.value = '';
  try {
    await props.api(`/api/bank-statements/lines/${encodeURIComponent(row.id)}/review`, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({classification: action.classification, note: action.note || ''}),
    });
    if (current !== reviewGeneration) return;
    await loadReviews();
    if (props.companyId === company) emit('changed');
  } catch (e) { if (current === reviewGeneration) reviewError.value = reviewErrorMessage(e); }
  finally { if (operation === reviewOperation) reviewBusy.value = null; }
}
onMounted(() => {loadReviews(); loadUnallocated(); loadUnallocatedOutgoing(); loadOldBatches(); feeSettingsPending = loadFeeSettings(); if (props.canDeleteStatements) loadAdminBatches();});
onUnmounted(() => {generation += 1; resumeGeneration += 1; reviewGeneration += 1; reviewOperation += 1; allocationGeneration += 1; allocationOperation += 1; outgoingGeneration += 1; outgoingOperation += 1; batchGeneration += 1; settingsGeneration += 1; reprocessGeneration += 1; adminGeneration += 1;});
watch(selectedOldBatch, () => {reprocessGeneration += 1; reprocessBusy.value = false; reprocessPreview.value = null; reprocessResult.value = null; reprocessError.value = ''; reprocessNotice.value = '';});

async function paymentDateCorrected(result) {
  const draft = preview.value, company = props.companyId;
  if (draft?.id !== result.batch_id) return;
  await resumeSaved(draft);
  if (company !== props.companyId) return;
  if (preview.value?.id === draft.id) notice.value = tx('Дата списания исправлена. Оплата учтена один раз.');
  emit('changed', 'payment-date');
}

const moreTools = ref(null), draftRowsPanel = ref(null), reviewRowsPanel = ref(null);
async function openPaymentSource(source, bankAccount) {
  if (!Number.isInteger(source?.line_id) || !Number.isInteger(source.batch_id)) return;
  const draft = source.status === 'preview', company = props.companyId;
  if (draft) {
    if (!props.canImport) return;
    await resumeSaved({id:source.batch_id, status:'preview', account:bankAccount});
    if (company !== props.companyId || preview.value?.id !== source.batch_id) return;
    pendingOnly.value = false;
  } else {
    if (source.status !== 'committed' || !props.canReview) return;
    await loadReviews();
    if (company !== props.companyId || !reviewsLoaded.value) return;
  }
  await nextTick();
  const panel = draft ? draftRowsPanel.value : reviewRowsPanel.value;
  if (!panel || company !== props.companyId) return;
  if (!draft) moreTools.value.open = true;
  panel.open = true;
  const target = panel.querySelector(`[data-bank-line="${source.line_id}"]`);
  if (target) {
    target.focus({preventScroll:true});
    target.scrollIntoView({block:'center'});
  } else {
    notice.value = tx('Статус строки изменился. Проверьте историю выписки.');
    panel.scrollIntoView({block:'start'});
  }
}
// 2.41.0: ярлык «Перенести операции на другой банк» на скрытой карточке «Банк и касса».
const operationsMove = ref(null);
async function openOperationsMove(sourceId, targetId = null) {
  if (moreTools.value) moreTools.value.open = true;
  return await operationsMove.value?.openOperationsMove(sourceId, targetId) ?? false;
}
function openTools() {
  const panel = moreTools.value;
  if (!panel) return;
  panel.open = true;
  panel.querySelector('summary')?.focus({preventScroll:true});
  panel.scrollIntoView?.({block:'start'});
}
defineExpose({openPaymentSource, openOperationsMove, openTools});

// 2.46.0: «Заменить выписку» — the new bank file repeats a confirmed statement and adds later days.
const extendPlan = ref(null), extendError = ref(''), extendBusy = ref(false);
const repeatedRows = computed(() => rows.value.filter(row => row.status === 'ambiguous_duplicate').length);
let extendGeneration = 0;
const extendChecking = ref(false);
watch(() => [preview.value, repeatedRows.value, props.companyId, props.canPost], ([draft, repeated]) => {
  ++extendGeneration;
  extendChecking.value = false;
  extendPlan.value = null; extendError.value = '';
  if (draft?.id && draft.status === 'preview' && repeated > 0 && props.canPost) checkExtend();
});
const closingRequests = computed(() => rows.value.filter(row => row.status === 'auto_pay_candidate'
  && row.posting_state !== 'pending' && (!row.installment || toCents(row.installment.remaining) === 0)).length);
async function checkExtend() {
  const current = extendGeneration, id = preview.value.id;
  extendChecking.value = true;
  try {
    const plan = await props.api(`/api/bank-statements/${encodeURIComponent(id)}/extend/preview`, {method: 'POST'});
    if (current !== extendGeneration || plan?.draft_id !== id) return;
    extendPlan.value = plan?.token && plan.target_id && Array.isArray(plan.old_period) && Array.isArray(plan.new_period) ? plan : null;
  } catch (exc) {
    if (current === extendGeneration) extendError.value = exc?.message || tx('Не удалось проверить замену выписки.');
  } finally { if (current === extendGeneration) extendChecking.value = false; }
}
async function commitExtend() {
  const plan = extendPlan.value;
  if (!plan?.token || plan.draft_id !== preview.value?.id || !props.canPost || busy.value || extendChecking.value || extendBusy.value) return;
  const company = props.companyId;
  let scope = generation;
  const current = () => company === props.companyId && scope === generation && props.canPost;
  extendBusy.value = true; extendError.value = '';
  try {
    const result = await props.api(`/api/bank-statements/${encodeURIComponent(plan.draft_id)}/extend/commit`, {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({token: plan.token, confirm: true})});
    if (!current() || preview.value?.id !== plan.draft_id || result.target_id !== plan.target_id) return;
    invalidate(); scope = generation; extendPlan.value = null; savedRefresh.value += 1;
    notice.value = tx('Выписка № {id} заменена новым файлом: добавлено строк {count}, период до {date}.',
      {id: result.target_id, count: result.added_lines, date: result.period_to});
    // 2.47.0: one action — the new lines are posted at once by the usual recheck (with every usual check).
    try {
      const check = await props.api(`/api/bank-statements/${encodeURIComponent(result.target_id)}/reprocess/preview`, {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({fee_category_id: feeId()})});
      if (!current()) return;
      if (check?.posting_summary?.partial_allowed === true && check.preview_token) {
        const done = await props.api(`/api/bank-statements/${encodeURIComponent(result.target_id)}/reprocess/commit`, {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({fee_category_id: feeId(), preview_token: check.preview_token, confirm: true})});
        if (!current()) return;
        notice.value += ' ' + tx('Проведено строк: {posted}. Осталось разобрать: {review}.', {posted: done.posted ?? 0, review: done.review ?? 0});
      } else {
        notice.value += ' ' + tx('Новые строки пока не проведены: учёт за эти дни не совпадает с банком. Откройте «Повторная проверка» этой выписки.');
      }
    } catch (exc) {
      if (!current()) return;
      notice.value += ' ' + tx('Новые строки пока не проведены. Откройте «Повторная проверка» этой выписки.');
    }
    emit('changed');
  } catch (exc) {
    if (current()) extendError.value = exc?.message || tx('Не удалось заменить выписку.');
  } finally { extendBusy.value = false; }
}

async function resumeSaved(item) {
  if (!props.canImport || !props.companyId || busy.value || reprocessBusy.value || !item?.id || item.status !== 'preview') return;
  const company = props.companyId, operation = ++resumeGeneration;
  const inScope = () => operation === resumeGeneration && props.companyId === company && props.canImport;
  invalidate(); busy.value = true;
  let current;
  try {
    // Wait for the company's fee setting before signing the refreshed preview.
    // The account/currency watcher must finish before the preview is assigned.
    await feeSettingsPending;
    if (!inScope()) return;
    const selected = bankAccounts.value.find(a => String(a.id) === String(item.account?.id));
    if (!selected || selected.currency !== item.account?.currency) throw Object.assign(new Error(tx('Счёт сохранённой выписки недоступен. Обновите список счетов и проверьте доступ.')), {safeMessage:true});
    feeTouched = true; settingsGeneration += 1;
    invalidate(); applyingResumeSelection = true;
    accountId.value = String(selected.id); currency.value = selected.currency;
    await nextTick();
    applyingResumeSelection = false;
    if (!inScope()) return;
    current = generation; busy.value = true;
    const result = await props.api(`/api/bank-statements/${encodeURIComponent(item.id)}/resume`, {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({fee_category_id: feeId()}),
    });
    if (!inScope() || current !== generation) return;
    if (result?.id !== item.id || result.status !== 'preview' || !result.preview_token || !Array.isArray(result.rows) || !result.statement || typeof result.full_reconciliation !== 'boolean' || String(result.account?.id) !== String(accountId.value) || result.account?.currency !== currency.value || !validSelection.value) throw Object.assign(new Error(tx('Не удалось проверить сохранённую выписку. Обновите список и откройте проверку снова.')), {safeMessage:true});
    preview.value = result; uncertain.value = false;
    notice.value = tx('Сохранённая проверка открыта. Сверка обновлена; проверьте счёт и валюту перед подтверждением.');
    // Start the overlap check before releasing the resumed draft's busy state.
    await nextTick();
  } catch (e) {
    if (!inScope() || (current !== undefined && current !== generation)) return;
    preview.value = null;
    savedRefresh.value += 1;
    if ([403,404,409].includes(e.status)) {
      error.value = e.message ? tx(e.message) : tx('Сохранённая проверка недоступна. Обновите список; подтверждённую выписку откройте в истории.');
      // A previous confirmation may have succeeded despite a lost reply.
      // Refresh displayed facts without sending another financial command.
      if ([404,409].includes(e.status)) emit('changed');
    } else error.value = (e.status || e.safeMessage) && e.message ? tx(e.message) : tx('Не удалось открыть сохранённую проверку. Повторите открытие: новая выписка и операции не создаются.');
  } finally {applyingResumeSelection = false; if (inScope() && (current === undefined || current === generation)) busy.value = false;}
}

async function refreshUncertain() {
  if (!uncertain.value || !preview.value) return;
  await resumeSaved({id: preview.value.id, status: 'preview', account: preview.value.account});
}

// Only retain the intent while waiting for the user to resolve a bank account.
// Concurrent file choices never upgrade a draft-only request to auto-posting.
let pendingProcess = false;
function rejectOversizedFile(file) {
  const message = statementSizeError(file);
  if (!message) return false;
  ++resumeGeneration;
  invalidate();
  error.value = tx(message);
  return true;
}
function stageDraft(event) {
  const file = event.target.files?.[0];
  event.target.value = '';
  if (!file || !props.canImport || uploadLocked.value) return;
  if (rejectOversizedFile(file)) return;
  error.value = '';
  pendingFile.value = null;
  stagedFile.value = file;
}
async function saveStaged() {
  if (!stagedFile.value || uploadLocked.value || !props.canImport) return;
  const file = stagedFile.value;
  stagedFile.value = null;
  await uploadFile(file, false);
}
function closeDraft() {
  if (!preview.value || uncertain.value || busy.value || extendBusy.value || reprocessBusy.value || reviewBusy.value !== null) return;
  ++resumeGeneration;
  invalidate();
  savedRefresh.value += 1;
  notice.value = tx('Черновик сохранён.');
}
async function upload(event, process = false) {
  const file = event.target.files?.[0];
  event.target.value = '';
  return uploadFile(file, process);
}
async function uploadFile(file, process) {
  if (!file || busy.value || reprocessBusy.value || stagedFile.value || uncertain.value) return;
  if (rejectOversizedFile(file)) return;
  const selectedId = uploadAccounts.value.length === 1 ? String(uploadAccounts.value[0].id) : '';
  if (selectedId && accountId.value !== selectedId) {
    const company = props.companyId;
    accountId.value = selectedId;
    await nextTick();
    if (props.companyId !== company || accountId.value !== selectedId) return;
  }
  return prepareUpload(file, selectedId, null, process);
}

async function selectUploadAccount(event) {
  const file = pendingFile.value, company = props.companyId, process = pendingProcess;
  accountId.value = event.target.value;
  await nextTick();
  if (file && company === props.companyId && validSelection.value) await prepareUpload(file, accountId.value, null, process);
}

async function loadFromDrive(process = true) {
  if (!driveFile.value || uploadLocked.value || preview.value || stagedFile.value || !props.canImport) return;
  await prepareUpload(null, '', driveFile.value, process);
}

async function prepareUpload(file, selectedId, drive = null, process = false) {
  if (busy.value || reprocessBusy.value || !props.canImport || !bankAccounts.value.length || (selectedId && !validSelection.value)) return;
  invalidate();
  if (!drive && (!/\.(xlsx?|html?)$/i.test(file.name) || !file.size)) {
    error.value = tx('Выберите непустую банковскую выписку IABS в формате XLSX, XLS или HTML.');
    return;
  }
  const company = props.companyId, operation = ++resumeGeneration, selectedCurrency = currency.value;
  let current;
  let autoCommit = false;
  busy.value = true;
  try {
    // Include the company's saved commission category even on an immediate upload.
    await feeSettingsPending;
    await nextTick();
    if (operation !== resumeGeneration || props.companyId !== company || !props.canImport || !bankAccounts.value.length) return;
    if (selectedId && (!validSelection.value || accountId.value !== selectedId || currency.value !== selectedCurrency)) return;
    feeTouched = true;
    current = generation;
    busy.value = true;
    const params = new URLSearchParams();
    if (selectedId) {params.set('account_id', selectedId); params.set('currency', currency.value);}
    if (feeId() !== null) params.set('fee_category_id', String(feeId()));
    const result = drive ? await props.api(`/api/bank-statements/drive/preview${params.size ? '?' + params : ''}`, {
      method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({digest:drive.digest,token:drive.token,account_id:drive.account_id}),
    }) : await props.api(`/api/bank-statements/preview${params.size ? '?' + params : ''}`, {
      method: 'POST', headers: {'Content-Type': 'application/octet-stream', 'X-Filename': encodeURIComponent(file.name)}, body: file,
    });
    if (operation !== resumeGeneration || current !== generation) return;
    if (!result?.id || result.status !== 'preview' || !result.statement || !Array.isArray(result.rows)) throw new Error(N_('Некорректный ответ сервера'));
    const matched = bankAccounts.value.find(a => String(a.id) === String(result.account?.id));
    if (!matched || matched.currency !== result.account?.currency || (selectedId && selectedId !== String(matched.id))
        || (drive && (String(matched.id) !== String(drive.account_id) || matched.currency !== drive.currency))) {
      throw new Error(N_('Выбранный счёт или валюта изменились. Загрузите выписку снова.'));
    }
    if (!selectedId) {
      applyingResumeSelection = true;
      try {
        accountId.value = String(matched.id);
        await nextTick();
      } finally {applyingResumeSelection = false;}
      if (operation !== resumeGeneration || current !== generation) return;
    }
    preview.value = result;
    savedRefresh.value += 1;
    if (drive) driveFile.value = null;
    autoCommit = process === true && ready.value
      && result.full_reconciliation === true
      && result.posting_summary?.pending?.count === 0
      && repeatedRows.value === 0
      && !extendPlan.value;
  } catch (e) {
    if (operation !== resumeGeneration || (current !== undefined && current !== generation)) return;
    if (!drive && !selectedId && e.status === 409 && e.message === N_('Выберите банковский счёт для этой выписки.')) {
      pendingProcess = process === true;
      pendingFile.value = file;
    }
    else error.value = tx(e.message);
  }
  finally {if (operation === resumeGeneration && (current === undefined || current === generation)) busy.value = false;}
  if (autoCommit && operation === resumeGeneration && current === generation) await postPreview();
}

// 2.50.0: the button posts only after the account is confirmed. busy is set before the first await, so a double
// click or a repeated tap never sends a second commit; the server refuses a statement that is no longer a draft.
async function postStatement() {
  if (!accountConfirmed.value) return;
  await postPreview();
}

async function postPreview() {
  if (stagedFile.value || !ready.value || busy.value || reprocessBusy.value || reviewBusy.value !== null || extendPlan.value || extendChecking.value || extendBusy.value) return;
  const current = generation, id = preview.value.id;
  busy.value = true; error.value = ''; notice.value = '';
  try {
    const result = await props.api(`/api/bank-statements/${encodeURIComponent(id)}/commit`, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({confirm_account: true, confirm_currency: true, fee_category_id: feeId(), preview_token: preview.value.preview_token}),
    });
    if (current !== generation) return;
    if (result?.id !== id || result.status !== 'committed' || typeof result.full_reconciliation !== 'boolean') throw new Error();
    preview.value = null;
    savedRefresh.value += 1;
    postingResult.value = {...result, currency:currency.value};
    notice.value = tx('Подтверждение выписки завершено. Автоматически оплачено: {paid}; связано с оплатой: {linked}; требуется проверка: {review}.',
      {paid: result.auto_paid, linked: result.linked_paid, review: result.review});
    notice.value += ' ' + tx('Поступлений проведено: {income}, связано: {incomeLinked}; комиссий проведено: {fee}, связано: {feeLinked}.',
      {income: result.auto_income ?? 0, incomeLinked: result.income_linked ?? 0, fee: result.auto_fee ?? 0, feeLinked: result.fee_linked ?? 0});
    notice.value += ' ' + tx('Внешних списаний проведено: {outgoing}.', {outgoing: result.auto_outgoing ?? 0});
    notice.value += ' ' + tx('Других существующих операций связано: {other}.', {other: result.other_linked ?? 0});
    notice.value += ' ' + tx('Процентов по кредитам проведено: {interest}; связано: {linked}.',{interest:result.auto_interest ?? result.posted_interest ?? 0,linked:result.interest_linked ?? 0});
    // «На разбор» counts receipts and debits of the statement that lie in «Не распределено»: a sentence of its own.
    if (result.suspense?.count > 0) notice.value += ' ' + tx('В выписке «На разбор»: {count}. Укажите, что это, в списках «Поступления без статьи» и «Списания без статьи».', {count: result.suspense.count});
    if (carriedOnly(result)) notice.value += ' ' + tx('Все строки этой выписки обработаны. Счёт сверится с банком, когда разберут строки прошлых выписок, которые ждут проверки.');
    else if (result.full_reconciliation === false) notice.value += ' ' + tx('Проверенные строки обработаны. Спорные строки остаются на проверке; полная сверка счёта не завершена.');
    else if (result.full_reconciliation !== true) notice.value += ' ' + tx('Результат полной сверки не подтверждён. Обновите данные перед повторной обработкой.');
    holdResult();
    emit('changed');
    await Promise.all([loadReviews(), loadUnallocated(), loadUnallocatedOutgoing(), loadOldBatches()]);
  } catch (e) {
    if (current === generation) {
      // A lost response may hide a successful commit. Do not post it twice.
      if (e.status == null || e.status >= 500) {
        uncertain.value = true;
        savedRefresh.value += 1;
        error.value = tx('Ответ о загрузке не получен. Обновите данные и проверьте результат перед повторной загрузкой.');
      } else if (e.status === 409) {preview.value = null; savedRefresh.value += 1; error.value = tx('Данные изменились. Откройте сохранённую выписку и проверьте её снова.');}
      else error.value = tx(e.message);
    }
  } finally {
    accountConfirmed.value = false;
    if (current === generation) busy.value = false;
  }
}
</script>

<template>
  <section class="card bank-statements" aria-labelledby="bank-statements-title">
    <div class="card-h"><h2 id="bank-statements-title">{{tx('Банковские выписки')}}</h2></div>
    <div class="card-b">
      <div class="statement-toolbar" :style="{'--action-count': Number(canImport) + Number(canImport && canPost) + Number(canReview || canPost)}">
        <div v-if="canImport" class="bank-fields">
          <button type="button" :disabled="uploadLocked || !!stagedFile" @click="fileInput?.click()">{{tx('Загрузить выписку')}}</button>
          <input ref="fileInput" hidden type="file" accept=".xlsx,.xls,.html,.htm" :disabled="uploadLocked || !!stagedFile" @change="canPost ? upload($event, true) : stageDraft($event)">
          <button v-if="canPost" type="button" class="secondary" :disabled="uploadLocked || !!stagedFile" @click="draftInput?.click()">{{tx('Сохранить черновик')}}</button>
          <input v-if="canPost" ref="draftInput" hidden type="file" accept=".xlsx,.xls,.html,.htm" :disabled="uploadLocked || !!stagedFile" @change="stageDraft">
        </div>
        <StatementPaidRequests compact :api="api" :company-id="companyId" :can-view="canReview || canPost" :can-move="canMoveOperations" @changed="refreshResolution(true,N_('Заявки закрыты учтёнными списаниями. Данные выписки и отчётов обновляются.'))" @open-operations-move="openOperationsMove($event.from_account_id, $event.to_account_id)"/>
      </div>
      <div v-if="stagedFile" class="draft-strip">
        <div><strong>{{stagedFile.name}}</strong><div>{{tx('Только черновик. Остаток и заявки не изменятся.')}}</div></div>
        <div class="actions">
          <button type="button" class="secondary" @click="stagedFile = null">{{tx('Отмена')}}</button>
          <button type="button" :disabled="uploadLocked" @click="saveStaged">{{tx('Сохранить')}}</button>
        </div>
      </div>
      <p v-if="canImport && !uploadAccounts.length" class="sub">{{tx('Для загрузки выписки нужен действующий банковский счёт.')}}</p>
      <div v-if="canImport && driveFile && !preview && !postingResult && !pendingFile && !stagedFile" class="drive-offer">
        <div><strong>{{driveFile.account_name}}</strong> · {{formatShortDate(driveFile.start)}} – {{formatShortDate(driveFile.end)}}
          <div>{{tx('Остаток на конец {date}', {date:formatShortDate(driveFile.end)})}} <b class="num">{{money(driveFile.closing,driveFile.currency)}} {{driveFile.currency}}</b></div>
        </div>
        <div class="actions">
          <button type="button" :disabled="uploadLocked" @click="loadFromDrive(true)">{{tx('Загрузить из BANK')}}</button>
          <button v-if="canPost" type="button" class="secondary" :disabled="uploadLocked" @click="loadFromDrive(false)">{{tx('Сохранить черновик')}}</button>
        </div>
      </div>
      <p v-if="canImport && driveError" class="sub" role="status">{{tx('Не удалось проверить папку выписок. Загрузка с компьютера доступна.')}}</p>
      <div v-if="pendingFile" class="bank-fields">
        <label>{{tx('Выберите банковский счёт для этой выписки.')}}<select :value="''" :disabled="busy || reprocessBusy" @change="selectUploadAccount"><option value="" disabled>{{tx('Выберите счёт')}}</option><option v-for="a in uploadAccounts" :key="a.id" :value="String(a.id)">{{a.name}} · {{a.currency}}</option></select></label>
        <span>{{pendingFile.name}}</span>
        <button type="button" class="secondary" :disabled="busy" @click="pendingFile = null">{{tx('Отмена')}}</button>
      </div>
      <p v-if="busy" role="status">{{tx('Обрабатываем выписку…')}}</p>
      <p v-if="error" class="error" role="alert">{{error}}</p><p v-if="notice && !postingResult" role="status">{{notice}}</p>
      <button v-if="uncertain && canImport" type="button" class="secondary tiny" :disabled="busy || reprocessBusy" @click="refreshUncertain">{{tx('Обновить состояние выписки')}}</button>
      <template v-if="postingResult">
        <div class="statement-outcome" role="status">
          <span>{{tx('Закрыто заявок')}} <b>{{postingResult.auto_paid ?? 0}}</b></span>
          <span v-if="postingResult.partial_payments?.length">{{tx('Частично оплачено')}} <b>{{postingResult.partial_payments.length}}</b></span>
          <span v-if="postingResult.transit_count">{{tx('Деньги в пути')}} <b>{{postingResult.transit_count}}</b></span>
          <span v-if="postingResult.suspense?.count || postingResult.review">{{tx('На разбор')}} <b>{{(postingResult.suspense?.count ?? 0) + (postingResult.review ?? 0)}}</b></span>
        </div>
        <p v-for="part in postingResult.partial_payments" :key="part.number" class="num">
          <b>{{part.number}}</b> · {{tx('Оплачено {paid} из {total}', {paid:money(part.paid),total:money(part.original)})}} {{postingResult.currency}}
          · <b>{{tx('Осталось оплатить')}} {{money(part.remaining)}} {{postingResult.currency}}</b>
        </p>
        <p v-if="postingResult.posting_summary?.posted?.count > 0" role="status">{{tx('Проверенные строки обработаны. Новые операции отражены в остатке и Cash Flow.')}}</p>
        <p v-else-if="postingResult.posting_summary?.posted?.count === 0" role="status">{{tx('Сверка сохранена. Новых операций за это подтверждение нет.')}}</p>
        <p v-else role="status">{{tx('Сверка сохранена.')}}</p>
        <BankStatementPostingSummary :summary="postingResult.posting_summary" :currency="postingResult.currency" :result="true" :full-reconciliation="postingResult.full_reconciliation"/>
        <details class="bank-help"><summary>{{tx('Подробности проведения')}}</summary><p>{{notice}}</p></details>
      </template>
      <div v-if="preview && !stagedFile" class="bank-preview">
        <div class="draft-heading">
          <h3>{{tx('Проверка выписки')}} <small v-if="preview.status === 'preview' && preview.id">{{tx('Черновик № {id}',{id:preview.id})}}</small></h3>
          <div v-if="preview.status === 'preview' && preview.id && !busy && !uncertain" class="actions">
            <span>{{tx('Черновик сохранён.')}}</span>
            <button type="button" class="secondary" :disabled="reprocessBusy || extendBusy || reviewBusy !== null" @click="closeDraft">{{tx('Закрыть')}}</button>
          </div>
        </div>
        <p>{{tx('Счёт в файле')}}: <b>{{preview.statement.account_number}}</b> · {{tx('Счёт на сайте')}}: <b>{{preview.account.name}} · {{preview.account.currency}}</b></p>
        <p>{{tx('Период')}}: {{formatShortDate(preview.statement.period_from)}} – {{formatShortDate(preview.statement.period_to)}}</p>
        <div class="bank-summary">
          <div><span>{{tx('Остаток на начало {date}', {date:formatShortDate(preview.statement.period_from)})}}</span><b>{{money(preview.statement.opening_balance)}} {{currency}}</b></div>
          <div><span>{{tx('Поступления по выписке')}}</span><b>{{money(preview.statement.credit_total)}} {{currency}}</b></div>
          <div><span>{{tx('Списания по выписке')}}</span><b>{{money(preview.statement.debit_total)}} {{currency}}</b></div>
          <div><span>{{tx('Остаток на конец {date}', {date:formatShortDate(preview.statement.period_to)})}}</span><b>{{money(preview.statement.closing_balance)}} {{currency}}</b></div>
        </div>
        <p v-if="hasSummaryCounts && !extendPlan && !extendChecking" class="big-line">{{tx('Проведётся строк: {ready}. Заявок закроется: {requests}. Останется разобрать: {pending}.',{ready:postingSummary.ready.count,requests:closingRequests,pending:postingSummary.pending.count})}}</p>
        <p v-if="hasSummaryCounts && !extendPlan && !extendChecking && suspenseReady > 0" class="sub">{{tx('Из них «На разбор»: {count}. Программа не знает, что это, и проведёт их в «Не распределено»: остаток по учёту сойдётся с банком, а указать, что это, можно после.',{count:suspenseReady})}}</p>
        <p v-if="preview.opening_matches === true && preview.earlier_waiting?.explains" class="sub" role="status">{{postingSummary?.partial_allowed === true ? tx('Начальный остаток отличается от учёта ровно на строки прошлых выписок, которые ждут проверки: {count} (списания {debit}, поступления {credit} {currency}). Выписка проводится; счёт сверится с банком, когда их разберут.',{count:preview.earlier_waiting.count,debit:money(preview.earlier_waiting.debit_total),credit:money(preview.earlier_waiting.credit_total),currency}) : tx('Начальный остаток отличается от учёта ровно на строки прошлых выписок, которые ждут проверки: {count} (списания {debit}, поступления {credit} {currency}).',{count:preview.earlier_waiting.count,debit:money(preview.earlier_waiting.debit_total),credit:money(preview.earlier_waiting.credit_total),currency})}}</p>
        <p v-if="preview.opening_matches === true && preview.earlier_waiting?.explains && Number(postingSummary?.carried ?? 0) > 0" class="sub">{{tx('По учёту денег меньше, чем в банке: поступления прошлых выписок на {amount} {currency} ещё на проверке. Списание, на которое не хватит денег по учёту, останется на проверке.',{amount:money(postingSummary.carried),currency})}}</p>
        <div v-if="preview.status === 'preview' && repeatedRows > 0 && canPost && !extendError" class="bank-preview">
          <p v-if="extendChecking" role="status">{{tx('Проверяю…')}}</p>
          <template v-if="extendPlan">
            <h3>{{tx('Дополнить выписку № {id} по {date}', {id:extendPlan.target_id,date:formatShortDate(extendPlan.new_period[1])})}}</h3>
            <p v-if="extendPlan.file_start && extendPlan.file_start < extendPlan.old_period[0]" class="sub">{{tx('Строки до {date} останутся вне объединения. Входящий остаток проверен и совпадает: {amount} {currency}.',{date:formatShortDate(extendPlan.old_period[0]),amount:money(extendPlan.opening),currency})}}</p>
            <p role="status">{{tx('Уже учтено строк: {kept}. Добавится: {added}, включая {late} за {date}.',{kept:extendPlan.kept_lines,added:extendPlan.new_lines,late:extendPlan.last_day_added,date:formatShortDate(extendPlan.old_period[1])})}}</p>
            <p>{{tx('Новые поступления {credit}, списания {debit}. По банку на конец {date} — {amount} {currency}.',{credit:money(extendPlan.new_credit_total),debit:money(extendPlan.new_debit_total),date:formatShortDate(extendPlan.new_period[1]),amount:money(extendPlan.new_closing),currency})}}</p>
            <details v-if="extendPlan.days?.length"><summary>{{tx('Остатки по дням до проведения')}}</summary>
              <div class="table-scroll"><table><thead><tr><th>{{tx('Дата')}}</th><th>{{tx('Новых строк')}}</th><th>{{tx('По банку')}}</th><th>{{tx('По журналу')}}</th><th>{{tx('Банк минус журнал')}}</th></tr></thead>
              <tbody><tr v-for="day in extendPlan.days" :key="day.date"><td>{{formatShortDate(day.date)}}</td><td>{{day.added}}</td><td>{{money(day.bank)}}</td><td>{{money(day.book)}}</td><td>{{money(day.difference)}}</td></tr></tbody></table></div>
            </details>
            <p class="sub">{{tx('Связи сохранятся. Спорные строки останутся на проверке.')}}</p>
            <button type="button" :disabled="busy || extendBusy || reprocessBusy" @click="commitExtend">{{tx('Объединить и провести проверенные строки')}}</button>
          </template>
        </div>
        <p v-if="preview.status === 'preview' && repeatedRows > 0 && extendError" class="sub">{{tx('Заменить старую выписку этим файлом нельзя: {reason}',{reason:tx(extendError)})}}</p>
        <label v-if="ready && !extendPlan && !extendChecking" class="confirm"><input type="checkbox" :checked="accountConfirmed" @change="accountConfirmed = $event.target.checked === true" :disabled="busy || reprocessBusy || reviewBusy !== null"> {{nothingToPost ? tx('Подтверждаю счёт {account} ({currency}). Все строки останутся на проверке.',{account:preview.account.name,currency}) : tx('Подтверждаю счёт {account} ({currency}).',{account:preview.account.name,currency})}}</label>
        <div v-if="ready && !extendPlan && !extendChecking" class="actions"><button type="button" :disabled="!accountConfirmed || busy || reprocessBusy || reviewBusy !== null" @click="postStatement">{{nothingToPost ? tx('Подтвердить выписку') : tx('Провести выписку')}}</button></div>
        <template v-if="!extendPlan && !extendChecking">
          <p v-if="ready && nothingToPost" class="sub">{{tx('Проводить пока нечего. Подтверждённая выписка нужна, чтобы следующая сверилась с банком.')}}</p>
          <p v-else-if="ready" class="sub">{{tx('Отметьте счёт и нажмите «Провести выписку»: проведутся проверенные строки. Спорные строки останутся бухгалтеру.')}}</p>
          <p v-else-if="canPost && !uncertain && hasSummaryCounts && postingSummary.ready.count === 0 && postingSummary.linked.count === 0 && postingSummary.pending.count > 0" class="sub">{{tx('Черновик сохранён.')}}</p>
          <p v-else-if="canPost && !uncertain" class="sub">{{tx('Черновик сохранён. Для проведения нужна повторная проверка.')}}</p>
          <p v-if="preview.opening_matches === false" class="error" role="alert">{{tx('Начальный остаток не совпадает: на сайте {amount} {currency}. Готовность каждой строки показана ниже; счёт остаётся несверенным.',{amount:preview.site_opening == null ? '—' : money(preview.site_opening),currency})}}</p>
          <p v-if="preview.opening_matches === false && preview.earlier_waiting?.count > 0" class="sub">{{tx('Строки прошлых выписок, которые ждут проверки ({count}), эту разницу не объясняют: часть из них уже записана вручную или разница другая.',{count:preview.earlier_waiting.count})}}</p>
          <p v-if="preview.opening_matches === false && preview.earlier_waiting?.doubtful > 0" class="sub">{{tx('Сначала разберите возможные повторы в прошлых выписках: {count}.',{count:preview.earlier_waiting.doubtful})}}</p>
        </template>
        <p v-if="postingSummary?.blocking_reason && !extendPlan && !extendChecking" class="error" role="alert">{{tx(postingSummary.blocking_reason)}}</p>
        <p v-if="preview.statement.ready !== true || preview.statement.balance_matches !== true || preview.statement.declared_totals_match === false" class="error" role="alert">{{tx('Остатки или обороты выписки не подтверждены. Исправьте файл до загрузки.')}}</p>
        <button v-if="pendingRows.length && !extendPlan && !extendChecking" type="button" class="secondary" @click="showPendingRows">{{tx('Показать спорные строки ({count})',{count:pendingRows.length})}}</button>
        <details ref="draftRowsPanel" class="statement-source"><summary>{{pendingOnly ? tx('Строки на проверке') : tx('Все строки выписки')}}</summary>
        <button v-if="pendingOnly" type="button" class="secondary tiny" @click="pendingOnly = false">{{tx('Показать все строки')}}</button>
        <div class="table-scroll"><table><thead><tr><th>{{tx('Дата')}}</th><th>{{tx('Контрагент / документ')}}</th><th>{{tx('Назначение')}}</th><th>{{tx('Движение')}}</th><th>{{tx('Результат сверки')}}</th></tr></thead><tbody>
          <tr v-for="row in (pendingOnly ? pendingRows : rows)" :key="row.id" :data-bank-line="row.id" tabindex="-1"><td>{{formatShortDate(row.date)}}</td><td>{{row.correspondent_name}}<small>{{row.correspondent_inn || '—'}} · {{row.document_number}}</small></td><td>{{row.purpose}}</td><td>{{directionLabel(row.direction)}}<small>{{money(row.amount)}} {{currency}}</small></td><td>{{rowLabel(row,preview.full_reconciliation)}}<CashFundingBankCaption :row="row" :currency="currency"/><small v-if="categoryName(row)">{{tx('Статья')}}: {{categoryName(row)}}</small><small v-if="categoryRuleLabel(row)">{{categoryRuleLabel(row)}}</small><small v-if="row.suspense_hint && row.suspense_hint !== row.reason">{{tx(row.suspense_hint)}}</small><small v-if="row.reason">{{tx(row.reason)}}</small><small v-if="row.request_id">{{tx('Заявка №{id}',{id:row.request_id})}}</small><small v-if="row.status === 'manual_match' && row.classification?.startsWith('paid:')">{{tx('Дата оплаты')}}: {{row.classification.slice(5)}}</small>
            <div v-if="canPost && row.status === 'review' && row.direction === 'out' && !row.uncertain" class="review-actions">
              <button type="button" class="secondary" :disabled="reviewBusy !== null" @click="findCandidates(row,true)">{{tx('Найти учтённую оплату')}}</button>
              <template v-if="matchActions[row.id]">
                <p>{{tx('Дата по выписке')}}: {{formatShortDate(row.date)}}</p>
                <p v-if="!matchActions[row.id].items.length">{{tx('Подходящие заявки не найдены.')}}</p>
                <template v-else>
                  <label>{{tx('Выберите заявку')}}<select v-model="matchActions[row.id].selected" :disabled="reviewBusy !== null" @change="resetSelectionConfirmation(matchActions,row)"><option value="">{{tx('Выберите заявку')}}</option><option v-for="candidate in matchActions[row.id].items" :key="candidate.id" :value="String(candidate.id)">{{candidate.number}} · {{candidate.counterparty}} · {{candidate.counterparty_inn}} · {{money(candidate.amount,currency)}} {{currency}} · {{tx('Дата оплаты')}}: {{formatShortDate(candidate.date)}} · {{candidateStatus(candidate.status)}}</option></select></label>
                  <label>{{tx('Причина сопоставления (не менее 10 символов)')}}<input v-model="matchActions[row.id].note" :disabled="reviewBusy !== null"></label>
                  <label><input v-model="matchActions[row.id].confirm" type="checkbox" :disabled="reviewBusy !== null"> {{tx('Подтверждаю связь с уже учтённой оплатой.')}}</label>
                  <button type="button" :disabled="reviewBusy !== null || !matchActions[row.id].selected || !matchActions[row.id].confirm || matchActions[row.id].note.trim().length < 10" @click="matchRequest(row,true)">{{tx('Подтвердить сопоставление')}}</button>
                </template>
              </template>
            </div></td></tr>
        </tbody></table></div>
        </details>
        <details v-if="!extendPlan && !extendChecking" class="bank-help">
        <summary>{{tx('Подробности сверки')}}</summary>
        <p>{{tx('Владелец счёта')}}: {{preview.statement.owner_name || '—'}} · {{tx('ИНН')}}: {{preview.statement.owner_inn || '—'}}</p>
        <BankDraftSelection v-if="canImport && preview.status==='preview' && preview.id" :key="companyId + ':' + preview.id" :api="api" :batch-id="preview.id" :disabled="busy || reprocessBusy || reviewBusy !== null"/>
        <BankPaymentDate v-if="preview.can_correct_payment_date && !busy" :key="companyId + ':' + preview.id" :api="api" :batch-id="preview.id" @corrected="paymentDateCorrected"/>
        <BankStatementIncome :statement="preview.statement" :rows="rows" :currency="currency"/>
        <p v-if="preview.opening_matches === true && preview.earlier_waiting?.explains" class="sub">{{tx('Начальный остаток отличается от учёта ровно на строки прошлых выписок, которые ждут проверки ({count}).',{count:preview.earlier_waiting.count})}}</p>
        <p v-else-if="preview.opening_matches === true" class="good-text">{{tx('Начальный остаток выписки совпадает с остатком на сайте: {amount} {currency}.',{amount:money(preview.site_opening),currency})}}</p>
        <p v-if="preview.statement.ready === true && preview.statement.balance_matches === true && preview.statement.declared_totals_match !== false" class="good-text">{{tx('Баланс выписки сходится.')}}</p>
        <p v-if="preview.full_reconciliation === true" class="good-text">{{tx('Все строки готовы к полной сверке. Результат будет перепроверен при подтверждении.')}}</p>
        <p v-else-if="preview.full_reconciliation === false && ready" class="sub">{{tx('После подтверждения сервер проведёт доступные проверенные строки. Спорные строки останутся на проверке; счёт останется несверенным.')}}</p>
        <p v-else-if="typeof preview.full_reconciliation !== 'boolean'" class="error" role="alert">{{tx('Сервер не подтвердил полную сверку. Загрузите выписку заново.')}}</p>
        <p>{{tx('Точных совпадений с заявками: {n}',{n:count('auto_pay_candidate')})}} · {{tx('Уже оплачено на сайте: {n}',{n:count('paid_match')})}} · {{tx('На проверку: {n}',{n:pendingRows.length})}}</p>
        <BankStatementPostingSummary :summary="preview.posting_summary" :currency="currency" :full-reconciliation="preview.full_reconciliation"/>
        <BankStatementExpenses :statement="preview.statement" :rows="rows" :currency="currency"/>
        <p v-if="canViewCashFlow" class="sub">{{tx('Cash Flow показывает месяцы с первого числа начального месяца до даты окончания выписки. Если выписка охватывает разные годы, предыдущий год откройте отдельно.')}}</p>
        <button v-if="canViewCashFlow" type="button" class="secondary tiny" @click="emit('cash-flow',{currency,period_from:preview.statement.period_from,period_to:preview.statement.period_to})">{{tx('Открыть Cash Flow')}}</button>
        <p class="sub">{{tx('После подтверждения заявка оплачивается автоматически только при наличии права оплаты и успешном прохождении проверок. В остальных случаях строка останется бухгалтеру на проверку.')}}</p>
        <p class="sub">{{tx('Каждая проверенная строка проводится с учётом прав, остатков и отсутствия повторов. Спорные строки не становятся фактом.')}}</p>
        </details>
      </div>

      <p v-if="feeSettingsError" class="error" role="alert">{{feeSettingsError}}</p>
      <div v-if="(canReview || canPost || canImport) && unreconciledAccounts.length" class="bank-preview" role="status">
        <p>{{tx('Банк уже списал эти суммы. Они уменьшают доступный остаток, пока строки ждут разбора.')}}</p>
        <ul><li v-for="a in unreconciledAccounts" :key="a.id">{{a.name}} · {{a.currency}} — {{tx('Выписок с такими строками: {n}',{n:a.unreconciled_statements - waitingOnly(a)})}}
          <button v-for="batch in oldBatches.filter(b => b.requires_reconciliation && !b.waits_earlier && b.account_id === a.id)" :key="batch.id" type="button" class="secondary tiny" :disabled="busy || reprocessBusy" @click="openBlockedStatement(batch)">{{tx('Открыть выписку')}} · {{batch.period_from}} — {{batch.period_to}}</button>
          <span v-if="waitingOnly(a) > 0" class="sub"> {{tx('Ещё выписок, которые проведены полностью и ждут только этих строк: {m}. В них делать ничего не нужно.',{m:waitingOnly(a)})}}</span>
        </li></ul>
      </div>
      <p v-if="canImport && !canPost" class="sub">{{tx('Для проведения поступлений и комиссий требуется право записи операций.')}}</p>
      <p v-if="account && currency && !validSelection" class="error" role="alert">{{tx('Валюта выписки должна совпадать с валютой выбранного счёта.')}}</p>

      <details ref="moreTools" class="bank-tools">
        <summary>{{tx('Скрыть историю и сверку')}}</summary>
        <slot name="comparison"/>
      <BankOperationsMove ref="operationsMove" :api="api" :accounts="accounts" :company-id="companyId" :can-move="canMoveOperations" @changed="refreshResolution(true,N_('Операции перенесены на другой банк. Данные выписок и отчётов обновляются.'))"/>
      <SavedBankStatements :api="api" :company-id="companyId" :can-resume="canImport" :busy="busy || reprocessBusy" :refresh-key="savedRefresh" @resume="resumeSaved"/>
      <details v-if="!preview" class="bank-help">
        <summary>{{tx('Как работает сверка')}}</summary>
        <p class="sub">{{tx('Загрузите выписку и проверьте счёт. После подтверждения совпадения обрабатываются с учётом прав и проверок; спорные операции попадут бухгалтеру.')}}</p>
        <p class="sub">{{tx('Автоматически сопоставляется только единственная заявка с теми же счётом, суммой, ИНН и плановой датой оплаты.')}}</p>
        <p class="sub">{{tx('Внешние поступления и списания без определённой статьи относятся к «Не распределено». Возможные собственные переводы, неясные комиссии, заявки и повторы остаются на проверке.')}}</p>
        <p class="sub">{{tx('Банковские комиссии и проценты по кредитам показаны отдельно. Неоднозначные удержания остаются на проверке.')}}</p>
        <p class="sub">{{tx('Классификация помогает проверить выписку и сама по себе не создаёт операцию. Проведённые суммы учитываются в остатке и Cash Flow.')}}</p>
        <p v-if="canAllocate" class="sub">{{tx('Поступления уже проведены. Выберите статью и укажите основание, чтобы распределить их в Cash Flow без повторной операции.')}}</p>
        <p v-if="canAllocate" class="sub">{{tx('Списания уже проведены. До назначения статьи они не учитываются в её бюджете. После назначения изменится фактическое использование бюджета. При превышении жёсткого лимита сначала пересмотрите бюджет; для мягкого лимита укажите обоснование. Повторной операции не будет.')}}</p>
        <p v-if="canPost" class="sub">{{tx('Проверьте ранее загруженную выписку заново. До подтверждения операции и остатки не изменятся.')}}</p>
      </details>
      <details class="bank-help">
        <summary>{{tx('Настройки и управление выписками')}}</summary>
      <BankStatementCategoryRules :api="api" :company-id="companyId" :categories="categories" :can-view="canImport||canReview||canPost||canAllocate||canViewHistory" :can-manage="canManageFee" :disabled="busy||reprocessBusy||reviewBusy!==null" @changed="categoryRulesChanged"/>
      <details v-if="canDeleteStatements" class="review-list">
        <summary>{{tx('Удаление выписки администратором')}}</summary>
        <p class="sub">{{tx('Удаление отменяет операции, созданные этой выпиской, и их влияние на остатки и отчёты. Ранее существовавшие связанные операции сохраняются.')}}</p>
        <p class="sub">{{tx('Оплаченные заявки и подтверждённые поступления вернутся к предыдущему состоянию, если их оплата была создана этой выпиской. История действий сохраняется.')}}</p>
        <button type="button" class="secondary tiny" :disabled="adminBusy" @click="loadAdminBatches">{{tx('Обновить список выписок')}}</button>
        <p v-if="adminError" class="error" role="alert">{{tx(adminError)}}</p><p v-if="adminNotice" role="status">{{adminNotice}}</p>
        <p v-if="adminLoaded && !adminBatches.length" class="sub">{{tx('Загруженных выписок нет.')}}</p>
        <div v-if="adminBatches.length" class="table-scroll"><table><thead><tr><th>{{tx('Выписка')}}</th><th>{{tx('Счёт')}}</th><th>{{tx('Период')}}</th><th>{{tx('Операции')}}</th><th></th></tr></thead><tbody>
          <tr v-for="batch in adminBatches" :key="batch.id"><td>{{batch.filename}}<small v-if="batch.status === 'preview'">{{tx('Предпросмотр')}}</small><small v-else-if="batch.status === 'committed'">{{tx('Подтверждена')}}</small></td><td>{{batch.account_name}} · {{batch.currency}}</td><td>{{formatShortDate(batch.period_from)}} – {{formatShortDate(batch.period_to)}}</td><td>{{tx('Создано выпиской: {n}',{n:batch.operation_count})}}<small>{{tx('Ранее существовало: {n}',{n:batch.linked_count})}}</small></td><td><button type="button" class="secondary tiny" :disabled="adminBusy || deleteUncertain" @click="selectDeleteBatch(batch)">{{tx('Удалить выписку')}}</button></td></tr>
        </tbody></table></div>
        <div v-if="deleteBatchId !== null" class="review-actions">
          <p><b>{{tx('Подтвердите удаление выписки')}}</b>: {{deletePreview?.filename}} · {{deletePreview?.account_name}} · {{deletePreview?.currency}} · {{formatShortDate(deletePreview?.period_from)}} – {{formatShortDate(deletePreview?.period_to)}}</p>
          <p>{{tx('Создано выпиской: {n}',{n:deletePreview?.operation_count})}} · {{tx('Ранее существовало: {n}',{n:deletePreview?.linked_count})}}</p>
          <p class="sub">{{tx('Операции, созданные этой выпиской, будут отменены. Действие может быть отклонено, если нарушатся остатки или есть зависимые операции.')}}</p>
          <label>{{tx('Причина удаления (не менее 10 символов)')}}<input v-model="deleteReason" :disabled="adminBusy || deleteUncertain"></label>
          <label><input v-model="deleteConfirmed" type="checkbox" :disabled="adminBusy || deleteUncertain"> {{tx('Подтверждаю удаление выписки и отмену созданных ею операций.')}}</label>
          <div class="form-actions"><button type="button" class="secondary" :disabled="adminBusy" @click="deleteBatchId = null">{{tx('Отмена')}}</button><button type="button" class="danger" :disabled="adminBusy || deleteUncertain || !deleteConfirmed || deleteReason.trim().length < 10" @click="deleteStatement">{{tx('Удалить выписку и отменить операции')}}</button></div>
        </div>
      </details>
      <label v-if="canImport || canPost" class="bank-category">{{tx('Статья банковских комиссий')}}<select v-model="feeCategoryId" :disabled="busy || reprocessBusy" @change="feeTouched = true; feeSettingsError = ''"><option value="">{{tx('Автоматический выбор статьи комиссии')}}</option><option v-for="c in feeCategories" :key="c.id" :value="String(c.id)">{{c.name}}</option></select></label>
      <p v-if="canPost && !canManageFee" class="sub">{{tx('Выбор статьи комиссии не меняет общую настройку компании.')}}</p>
      </details>
      <details ref="reviewRowsPanel" class="review-list">
        <summary>{{tx('Операции для проверки бухгалтера')}}<span v-if="reviewsLoaded"> ({{reviews.length}})</span></summary>
        <div>
        <p v-if="canLinkExistingBankFacts && !canReview" class="sub">{{tx('Администратор может связать повтор или перевод с уже проведённой операцией. Новая оплата не создаётся.')}}</p>
        <button v-if="canLinkExisting" type="button" class="secondary tiny" :disabled="reviewBusy !== null" @click="loadReviews">{{tx('Обновить список')}}</button>
        <p v-if="reviewError" class="error" role="alert">{{tx(reviewError)}}</p>
        <p v-else-if="reviewsLoaded && !reviews.length" class="sub">{{tx('Нет операций, ожидающих проверки.')}}</p>
        <div v-else-if="reviews.length" class="table-scroll"><table><thead><tr><th>{{tx('Дата')}}</th><th>{{tx('Контрагент / документ')}}</th><th>{{tx('Назначение')}}</th><th>{{tx('Движение')}}</th><th>{{tx('Результат сверки')}}</th></tr></thead><tbody>
          <tr v-for="row in reviews" :key="row.id" :data-bank-line="row.id" tabindex="-1"><td>{{formatShortDate(row.date)}}</td><td>{{row.correspondent_name}}<small>{{row.correspondent_inn || '—'}} · {{row.document_number}}</small></td><td>{{row.purpose}}</td><td>{{directionLabel(row.direction)}}<small>{{money(row.amount,row.currency)}} {{row.currency}}</small></td><td>{{label(row.status)}}<small v-if="row.reason">{{tx(row.reason)}}</small><small v-if="row.status === 'ambiguous_duplicate'">{{tx('Классификация сама не устраняет возможный повтор. Сопоставьте строку с ранее проведённой операцией.')}}</small>
            <div v-if="canLinkExisting && row.status === 'ambiguous_duplicate'" class="review-actions">
              <button type="button" class="secondary" :disabled="reviewBusy !== null" @click="findDuplicateCandidates(row)">{{tx('Найти ранее проведённую операцию')}}</button>
              <template v-if="duplicateActions[row.id]">
                <p v-if="!duplicateActions[row.id].items.length">{{tx('Подходящие проведённые строки не найдены. Повтор остаётся на проверке.')}}</p>
                <template v-else>
                  <label>{{tx('Выберите ранее проведённую строку')}}<select v-model="duplicateActions[row.id].selected" :disabled="reviewBusy !== null" @change="resetSelectionConfirmation(duplicateActions,row)"><option value="">{{tx('Выберите строку')}}</option><option v-for="candidate in duplicateActions[row.id].items" :key="candidate.line_id" :value="String(candidate.line_id)">{{formatShortDate(candidate.date)}} · {{candidate.document_number}} · {{candidate.account_name}} · {{money(candidate.amount,candidate.currency)}} {{candidate.currency}}</option></select></label>
                  <label>{{tx('Причина сопоставления (не менее 10 символов)')}}<input v-model="duplicateActions[row.id].note" :disabled="reviewBusy !== null"></label>
                  <label><input v-model="duplicateActions[row.id].confirm" type="checkbox" :disabled="reviewBusy !== null"> {{tx('Подтверждаю, что это повтор ранее проведённой операции.')}}</label>
                  <p class="sub">{{tx('Новая операция не создаётся; повтор исключается из дневного итога.')}}</p>
                  <button type="button" :disabled="reviewBusy !== null || !duplicateActions[row.id].selected || !duplicateActions[row.id].confirm || duplicateActions[row.id].note.trim().length < 10" @click="resolveDuplicate(row)">{{tx('Связать с проведённой операцией')}}</button>
                </template>
              </template>
            </div>
            <div v-if="canLinkExisting && ['review','reviewed'].includes(row.status)" class="review-actions">
              <button type="button" class="secondary" :disabled="reviewBusy !== null" @click="findTransferCandidates(row)">{{tx('Найти оформленный перевод')}}</button>
              <template v-if="transferActions[row.id]">
                <p v-if="!transferActions[row.id].items.length">{{tx('Подходящий оформленный перевод не найден. Строка остаётся на проверке.')}}</p>
                <template v-else>
                  <label>{{tx('Выберите оформленный перевод')}}<select v-model="transferActions[row.id].selected" :disabled="reviewBusy !== null" @change="resetSelectionConfirmation(transferActions,row)"><option value="">{{tx('Выберите перевод')}}</option><option v-for="candidate in transferActions[row.id].items" :key="candidate.ledger_id" :value="String(candidate.ledger_id)">{{formatShortDate(candidate.date)}} · {{candidate.from_account}} → {{candidate.to_account}} · {{candidate.reference}} · {{money(candidate.amount,candidate.currency)}} {{candidate.currency}}</option></select></label>
                  <template v-if="selectedTransfer(row)">
                    <p v-if="selectedTransfer(row).counterparty_account_confirmed === true" class="good-text">{{tx('Счёт другой стороны подтверждён выпиской.')}}</p>
                    <p v-else class="error" role="alert">{{tx('Счёт другой стороны не подтверждён выпиской. Проверьте реквизиты вручную перед сопоставлением.')}}</p>
                    <p class="sub">{{tx('Новая операция не создаётся. Выберите уже оформленный перевод между своими счетами.')}}</p>
                    <label>{{tx('Причина сопоставления (не менее 10 символов)')}}<input v-model="transferActions[row.id].note" :disabled="reviewBusy !== null"></label>
                    <label><input v-model="transferActions[row.id].confirm" type="checkbox" :disabled="reviewBusy !== null"> {{tx('Я проверил реквизиты и подтверждаю связь с оформленным переводом.')}}</label>
                    <button type="button" :disabled="reviewBusy !== null || !transferActions[row.id].confirm || transferActions[row.id].note.trim().length < 10" @click="linkTransfer(row)">{{tx('Связать с переводом')}}</button>
                  </template>
                </template>
              </template>
            </div>
            <div v-if="canReview && row.status === 'review' && row.direction === 'out'" class="review-actions">
              <button type="button" class="secondary" :disabled="reviewBusy !== null" @click="findCandidates(row)">{{tx('Найти заявку для сопоставления')}}</button>
              <template v-if="matchActions[row.id]">
                <p>{{tx('Дата по выписке')}}: {{formatShortDate(row.date)}}</p>
                <p v-if="!matchActions[row.id].items.length">{{tx('Подходящие заявки не найдены.')}}</p>
                <template v-else>
                  <label>{{tx('Выберите заявку')}}<select v-model="matchActions[row.id].selected" :disabled="reviewBusy !== null" @change="resetSelectionConfirmation(matchActions,row)"><option value="">{{tx('Выберите заявку')}}</option><option v-for="candidate in matchActions[row.id].items" :key="candidate.id" :value="String(candidate.id)">{{candidate.number}} · {{candidate.counterparty}} · {{candidate.counterparty_inn}} · {{money(candidate.amount,row.currency)}} {{row.currency}} · {{tx('Плановая дата')}}: {{formatShortDate(candidate.date)}} · {{candidateStatus(candidate.status)}}</option></select></label>
                  <label>{{tx('Причина сопоставления (не менее 10 символов)')}}<input v-model="matchActions[row.id].note" :disabled="reviewBusy !== null"></label>
                  <p v-if="matchActions[row.id].items.some(c => String(c.id) === matchActions[row.id].selected && c.approved_after_bank)" class="warning">{{tx('Банк исполнил платёж до согласования. Проверьте документ и получателя. Расход будет учтён датой банка, согласование сохранится.')}}</p>
                  <label><input v-model="matchActions[row.id].confirm" type="checkbox" :disabled="reviewBusy !== null"> {{tx('Подтверждаю сопоставление и оплату выбранной заявки.')}}</label>
                  <button type="button" :disabled="reviewBusy !== null || !matchActions[row.id].selected || !matchActions[row.id].confirm || matchActions[row.id].note.trim().length < 10" @click="matchRequest(row)">{{tx('Подтвердить сопоставление')}}</button>
                </template>
              </template>
            </div>
            <BankStatementResolution :api="api" :company-id="companyId" :row="row" :can-resolve="canResolveExceptions" :disabled="reviewBusy!==null" @working="resolutionWorking(row,$event)" @changed="refreshResolution(true)" @refresh="refreshResolution()"/>
            <div v-if="canReview" class="review-actions">
              <label>{{tx('Классификация')}}<select :value="reviewActions[row.id]?.classification || ''" :disabled="reviewBusy !== null" @change="reviewActions[row.id] = {...reviewActions[row.id], classification: $event.target.value}"><option value="">{{tx('Выберите классификацию')}}</option><option value="bank_fee">{{tx('Банковская услуга')}}</option><option value="internal_transfer">{{tx('Перевод между своими счетами')}}</option><option value="receipt">{{tx('Поступление')}}</option><option value="other">{{tx('Другое')}}</option><option value="unresolved">{{tx('Оставить на проверке')}}</option></select></label>
              <label>{{tx('Примечание')}}<input :value="reviewActions[row.id]?.note || ''" :disabled="reviewBusy !== null" @input="reviewActions[row.id] = {...reviewActions[row.id], note: $event.target.value}"></label>
              <button type="button" class="secondary" :disabled="reviewBusy !== null || !reviewActions[row.id]?.classification" @click="saveReview(row)">{{tx('Сохранить классификацию')}}</button>
            </div></td></tr>
        </tbody></table></div>
      </div>

      <div v-if="canAllocate" class="review-list">
        <h3>{{tx('Поступления без статьи')}}</h3>
        <p class="sub">{{tx('Здесь поступления, проведённые «На разбор»: деньги уже учтены, осталось указать статью.')}}</p>
        <button type="button" class="secondary tiny" :disabled="allocationBusy !== null" @click="loadUnallocated">{{tx('Обновить список')}}</button>
        <p v-if="allocationError" class="error" role="alert">{{tx(allocationError)}}</p>
        <p v-else-if="allocationLoaded && !unallocated.length" class="sub">{{tx('Нераспределённых поступлений нет.')}}</p>
        <div v-else-if="unallocated.length" class="table-scroll"><table><thead><tr><th>{{tx('Дата')}}</th><th>{{tx('Контрагент / документ')}}</th><th>{{tx('Счёт')}}</th><th>{{tx('Сумма')}}</th><th>{{tx('Статья и основание')}}</th></tr></thead><tbody>
          <tr v-for="row in unallocated" :key="row.id"><td>{{formatShortDate(row.date)}}</td><td>{{row.correspondent_name}}<small>{{row.correspondent_inn || '—'}} · {{row.document_number}}</small><small v-if="row.purpose">{{row.purpose}}</small><small v-if="row.hint" class="suspense-hint">{{tx(row.hint)}}</small></td><td>{{row.account_name}}</td><td>{{money(row.amount,row.currency)}} {{row.currency}}</td><td><div class="review-actions">
            <label>{{tx('Статья поступления')}}<select :value="allocationActions[row.id]?.categoryId || ''" :disabled="allocationBusy !== null" @change="allocationActions[row.id] = {...allocationActions[row.id], categoryId: $event.target.value}"><option value="">{{tx('Выберите статью')}}</option><option v-for="c in incomeCategories" :key="c.id" :value="String(c.id)" :disabled="String(c.id) === String(row.category_id)">{{c.name}}</option></select></label>
            <label>{{tx('Основание (не менее 10 символов)')}}<input :value="allocationActions[row.id]?.reason || ''" :disabled="allocationBusy !== null" @input="allocationActions[row.id] = {...allocationActions[row.id], reason: $event.target.value}"></label>
            <button type="button" :disabled="allocationBusy !== null || !row.edit_token || !allocationActions[row.id]?.categoryId || String(allocationActions[row.id]?.categoryId) === String(row.category_id) || (allocationActions[row.id]?.reason || '').trim().length < 10" @click="assignIncome(row)">{{tx('Назначить статью')}}</button>
            <button v-if="row.can_release" type="button" class="secondary" :title="tx('Отменяет автоматическую запись и возвращает строку на проверку, чтобы связать её с операцией, записанной вручную.')" :disabled="allocationBusy !== null || !row.edit_token || (allocationActions[row.id]?.reason || '').trim().length < 10" @click="releaseLine(row,'in')">{{releaseArmed === row.id ? tx('Подтвердить возврат на проверку') : tx('Вернуть на проверку')}}</button>
          </div></td></tr>
        </tbody></table></div>
      </div>

      <div v-if="canAllocate" class="review-list">
        <h3>{{tx('Списания без статьи')}}</h3>
        <p class="sub">{{tx('Здесь списания, проведённые «На разбор»: деньги уже учтены, осталось указать, что это. Заявку привязывают в блоке «Заявки, уже оплаченные банком».')}}</p>
        <button type="button" class="secondary tiny" :disabled="outgoingBusy !== null" @click="loadUnallocatedOutgoing">{{tx('Обновить список')}}</button>
        <p v-if="outgoingError" class="error" role="alert">{{tx(outgoingError)}}</p>
        <p v-else-if="outgoingLoaded && !outgoingUnallocated.length" class="sub">{{tx('Нераспределённых списаний нет.')}}</p>
        <div v-else-if="outgoingUnallocated.length" class="table-scroll"><table><thead><tr><th>{{tx('Дата')}}</th><th>{{tx('Контрагент / документ')}}</th><th>{{tx('Счёт')}}</th><th>{{tx('Сумма')}}</th><th>{{tx('Статья и основание')}}</th></tr></thead><tbody>
          <tr v-for="row in outgoingUnallocated" :key="row.id"><td>{{formatShortDate(row.date)}}</td><td>{{row.correspondent_name}}<small>{{row.correspondent_inn || '—'}} · {{row.document_number}}</small><small v-if="row.purpose">{{row.purpose}}</small><small v-if="row.hint" class="suspense-hint">{{tx(row.hint)}}</small></td><td>{{row.account_name}}</td><td>{{money(row.amount,row.currency)}} {{row.currency}}</td><td><div class="review-actions">
            <label>{{tx('Статья списания')}}<select :value="outgoingActions[row.id]?.categoryId || ''" :disabled="outgoingBusy !== null" @change="outgoingActions[row.id] = {...outgoingActions[row.id], categoryId: $event.target.value}"><option value="">{{tx('Выберите статью')}}</option><option v-for="c in feeCategories" :key="c.id" :value="String(c.id)" :disabled="String(c.id) === String(row.category_id)">{{c.name}}</option></select></label>
            <label>{{tx('Основание (не менее 10 символов)')}}<input :value="outgoingActions[row.id]?.reason || ''" :disabled="outgoingBusy !== null" @input="outgoingActions[row.id] = {...outgoingActions[row.id], reason: $event.target.value}"></label>
            <button type="button" :disabled="outgoingBusy !== null || !row.edit_token || !outgoingActions[row.id]?.categoryId || String(outgoingActions[row.id]?.categoryId) === String(row.category_id) || (outgoingActions[row.id]?.reason || '').trim().length < 10" @click="assignOutgoing(row)">{{tx('Назначить статью')}}</button>
            <button v-if="row.can_release" type="button" class="secondary" :title="tx('Отменяет автоматическую запись и возвращает строку на проверку, чтобы связать её с операцией, записанной вручную.')" :disabled="outgoingBusy !== null || !row.edit_token || (outgoingActions[row.id]?.reason || '').trim().length < 10" @click="releaseLine(row,'out')">{{releaseArmed === row.id ? tx('Подтвердить возврат на проверку') : tx('Вернуть на проверку')}}</button>
          </div></td></tr>
        </tbody></table></div>
      </div>

      </details>
      <BankStatementHistory :api="api" :company-id="companyId" :can-view="canViewHistory || canImport || canReview" :can-view-cash-flow="canViewCashFlow" :can-apply-rules="canPost" :refresh-key="savedRefresh" @cash-flow="emit('cash-flow',$event)" @changed="refreshResolution(true,N_('Статьи банковских операций обновлены. Данные выписки и отчётов обновляются.'))"/>
      <BankStatementRequestLinks :api="api" :company-id="companyId" :can-view="canReview || canPost" @changed="refreshResolution(true,N_('Заявки закрыты учтёнными списаниями. Данные выписки и отчётов обновляются.'))"/>
      <details v-if="canPost" class="review-list" ref="reprocessPanel">
        <summary>{{tx('Повторная проверка загруженной выписки')}}</summary>
        <p v-if="oldBatchesLoaded && !oldBatches.length" class="sub">{{tx('Выписок со строками для повторной проверки нет.')}}</p>
        <div class="bank-fields"><label>{{tx('Выберите выписку')}}<select v-model="selectedOldBatch" :disabled="busy || reprocessBusy"><option value="">{{tx('Выберите выписку')}}</option><option v-for="batch in oldBatches" :key="batch.id" :value="String(batch.id)">{{batch.account_name}} · {{batch.currency}} · {{formatShortDate(batch.period_from)}} – {{formatShortDate(batch.period_to)}} · {{batch.filename}}</option></select></label><button type="button" class="secondary" :disabled="!selectedOldBatch || busy || reprocessBusy" @click="previewOldBatch">{{tx('Проверить выписку')}}</button></div>
        <p v-if="reprocessError" class="error" role="alert">{{tx(reprocessError)}}</p><p v-if="reprocessNotice" role="status">{{reprocessNotice}}</p>
        <div v-if="reprocessPreview" class="bank-preview">
          <p>{{tx('Остаток на начало по выписке: {amount} {currency}; на сайте: {site} {currency}.',{amount:reprocessPreview.statement_opening == null ? '—' : money(reprocessPreview.statement_opening,oldCurrency),site:reprocessPreview.site_opening == null ? '—' : money(reprocessPreview.site_opening,oldCurrency),currency:oldCurrency})}}</p>
          <p v-if="reprocessPreview.opening_matches === false" class="error" role="alert">{{tx('Начальный остаток не совпадает. Поступления, комиссии и прочие списания останутся на проверке.')}}</p>
          <p v-else-if="reprocessPreview.opening_matches === true && reprocessPreview.earlier_waiting?.explains" class="sub" role="status">{{tx('Начальный остаток отличается от учёта ровно на строки прошлых выписок, которые ждут проверки ({count}).',{count:reprocessPreview.earlier_waiting.count})}}</p>
          <p v-else-if="reprocessPreview.opening_matches === true" class="good-text">{{tx('Начальный остаток выписки совпадает с остатком на сайте.')}}</p>
          <p v-if="reprocessPreview.opening_matches === false && reprocessPreview.earlier_waiting?.count > 0" class="sub">{{tx('Строки прошлых выписок, которые ждут проверки ({count}), эту разницу не объясняют: часть из них уже записана вручную или разница другая.',{count:reprocessPreview.earlier_waiting.count})}}</p>
          <p v-if="reprocessPreview.opening_matches === false && reprocessPreview.earlier_waiting?.doubtful > 0" class="sub">{{tx('Сначала разберите возможные повторы в прошлых выписках: {count}.',{count:reprocessPreview.earlier_waiting.doubtful})}}</p>
          <p v-if="reprocessPreview.full_reconciliation === true" class="good-text">{{tx('Все строки готовы к полной сверке. Результат будет перепроверен при подтверждении.')}}</p>
          <p v-else class="error" role="alert">{{tx('После подтверждения сервер проведёт доступные проверенные строки. Спорные строки останутся на проверке; счёт останется несверенным.')}}</p>
          <BankStatementPostingSummary :summary="reprocessPreview.posting_summary" :currency="oldCurrency" :full-reconciliation="reprocessPreview.full_reconciliation"/>
          <button v-if="reprocessReadyCount!==null" type="button" :disabled="busy || reprocessBusy || !reprocessPreview.preview_token || !reprocessHasWork" @click="commitOldBatch">{{reprocessActionLabel}}</button>
          <div class="table-scroll"><table><thead><tr><th>{{tx('Дата')}}</th><th>{{tx('Контрагент / документ')}}</th><th>{{tx('Движение')}}</th><th>{{tx('Результат сверки')}}</th></tr></thead><tbody><tr v-for="row in reprocessPreview.rows || []" :key="row.id"><td>{{formatShortDate(row.date)}}</td><td>{{row.correspondent_name}}<small>{{row.correspondent_inn || '—'}} · {{row.document_number}}</small></td><td>{{directionLabel(row.direction)}}<small>{{money(row.amount,row.currency || oldCurrency)}} {{row.currency || oldCurrency}}</small></td><td>{{rowLabel(row,reprocessPreview.full_reconciliation)}}<CashFundingBankCaption :row="row" :currency="row.currency || oldCurrency"/><small v-if="categoryName(row)">{{tx('Статья')}}: {{categoryName(row)}}</small><small v-if="categoryRuleLabel(row)">{{categoryRuleLabel(row)}}</small><small v-if="row.suspense_hint && row.suspense_hint !== row.reason">{{tx(row.suspense_hint)}}</small><small v-if="row.reason">{{tx(row.reason)}}</small></td></tr></tbody></table></div>
          <p class="sub">{{tx('Каждая проверенная строка проводится с учётом прав, остатков и отсутствия повторов. Спорные строки не становятся фактом.')}}</p>
          <button type="button" :disabled="busy || reprocessBusy || !reprocessPreview.preview_token || !reprocessHasWork" @click="commitOldBatch">{{tx('Подтвердить повторную обработку')}}</button>
        </div>
        <BankStatementPostingSummary v-if="reprocessResult" :summary="reprocessResult.posting_summary" :currency="reprocessResult.currency" :result="true" :full-reconciliation="reprocessResult.full_reconciliation"/>
        <p v-for="part in reprocessResult?.partial_payments" :key="part.number" class="num">
          {{part.number}} · {{tx('Частично оплачена')}} · <b>{{tx('Осталось оплатить')}} {{money(part.remaining)}} {{reprocessResult.currency}}</b>
        </p>
      </details>
      </details>
    </div>
  </section>
</template>

<style scoped>
.drive-offer{margin:12px 0;display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding:14px 16px;line-height:1.55;background:var(--soft,#f2f4ff);border-radius:12px;overflow-wrap:anywhere}
.statement-outcome{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0}
.statement-outcome span{padding:7px 12px;background:var(--soft,#f3f5fa);border-radius:10px}
.statement-outcome b{margin-left:6px;font-variant-numeric:tabular-nums}
.bank-tools:not([open]){display:none}
.bank-tools{scroll-margin-top:85px}
tr[data-bank-line]:focus{outline:2px solid var(--accent,#6539d5);outline-offset:-2px}
.bank-help{margin:8px 0 12px}.bank-help summary{cursor:pointer;font-weight:600;font-size:13px}.bank-help p{max-width:85ch}
.bank-tools{margin-top:16px}.bank-tools>summary,.statement-source>summary{padding:8px 0;cursor:pointer;font-weight:600}.review-list>summary{cursor:pointer;font-weight:600}
.bank-preview label.confirm{display:flex;align-items:center;gap:12px;padding:14px;border:1px solid var(--line,#dce0e8);border-radius:8px;font-weight:600;cursor:pointer}
.confirm input[type=checkbox]{flex:0 0 auto;width:20px;height:20px}
.bank-statements{margin:16px 0}.bank-fields{display:flex;gap:12px;flex-wrap:wrap;align-items:end}.bank-fields label,.bank-category{display:grid;gap:4px;min-width:170px}.bank-category{max-width:420px;margin-top:12px}.bank-preview,.review-list{margin-top:20px}.bank-summary{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}.bank-summary div{display:grid;gap:4px;padding:10px;background:#f5f6fb;border-radius:8px}.bank-summary b{font-variant-numeric:tabular-nums}.good-text{color:#167145}.confirm{display:block;margin:10px 0}.table-scroll td{max-width:340px;white-space:normal;overflow-wrap:anywhere}.table-scroll small{display:block}.form-actions{margin-top:12px}.review-actions{display:grid;gap:7px;margin-top:8px;min-width:200px}.review-actions label{display:grid;gap:3px}
.statement-toolbar{display:grid;grid-template-columns:repeat(var(--action-count),minmax(0,1fr));gap:12px;align-items:stretch}
.statement-toolbar>.bank-fields{display:contents}
.statement-toolbar>.bank-fields>button{min-width:0;min-height:40px;width:100%;justify-content:center;white-space:normal}
.draft-heading,.draft-strip{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:12px}
.draft-heading h3{margin:0}
.draft-heading .actions span{font-size:13px;color:var(--mut)}
.draft-strip{padding:14px 16px;background:var(--surface-muted);border-radius:12px;margin-top:12px;overflow-wrap:anywhere}
.draft-strip .actions,.draft-heading .actions,.drive-offer .actions{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
@media(max-width:800px){.statement-toolbar{grid-template-columns:1fr;gap:8px}.draft-strip .actions,.drive-offer .actions{width:100%}.draft-strip button,.drive-offer button{flex:1 1 auto;white-space:normal}}
</style>
