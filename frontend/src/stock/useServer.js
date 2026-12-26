// Обмен с сервером для списков, карточек и форм «Склада» и «Закупок»: поздний ответ не заменяет новый,
// запрос, прерванный сменой компании, молчит, а после ошибки введённое остаётся в форме.
import {ref, computed, onUnmounted} from 'vue';
import {N_} from '../i18n/index.js';

const MAX_LINES = 200, TOO_LONG = N_('В одном документе не больше 200 строк. Проведите его частями.');
const NO_ANSWER = N_('Сервер не ответил. Проверьте соединение и повторите: второй документ от повтора не появится.');
// Отказ проверки полей приходит по-английски: «reason: String should have at least 10 characters».
const FIELDS = N_('Проверьте поля формы: одно из значений пустое, слишком короткое или слишком длинное. Пробелы в начале и в конце не считаются.');
// Повтор после потерянного ответа: форма отправляет тот же ключ, и сервер называет уже сохранённый номер.
const ALREADY = /^Этот (?:документ уже проведён|заказ уже сохранён) под № (\d+)\./;

export function useServer(props) {
  const loading = ref(false), saving = ref(false), error = ref('');
  let active = true, sequence = 0;
  function report(e) {
    if (e.name !== 'AbortError') error.value = e.status == null || e.message === N_('Некорректный ответ сервера') ? NO_ANSWER : e.status === 422 && /^[\w.]*: [A-Z]/.test(e.message) ? FIELDS : e.message;
  }
  async function read(url) {
    const id = ++sequence;
    loading.value = true;
    error.value = '';
    try {
      const data = await props.api(url);
      return active && id === sequence ? data : null;
    } catch (e) {
      if (active && id === sequence) report(e);
      return null;
    } finally {
      if (active && id === sequence) loading.value = false;
    }
  }
  // Возвращает ответ сервера, {number, repeated: true} для уже сохранённого документа или null после ошибки.
  async function send(method, url, body) {
    if (saving.value) return null;
    if (body?.lines?.length > MAX_LINES) {
      error.value = TOO_LONG;
      return null;
    }
    saving.value = true;
    error.value = '';
    try {
      const data = await props.api(url, {method, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body ?? {})});
      return active ? data : null;
    } catch (e) {
      if (!active) return null;
      const [, number] = e.status === 409 && ALREADY.exec(e.message) || [];
      if (number) return {number: Number(number), repeated: true};
      report(e);
      return null;
    } finally {
      if (active) {
        // Чтение, начатое до ответа на запись, уже устарело.
        sequence++;
        loading.value = saving.value = false;
      }
    }
  }
  onUnmounted(() => { active = false; });
  return {busy: computed(() => loading.value || saving.value), saving, error, read, send};
}
