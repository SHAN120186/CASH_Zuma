// Вход действует час, а длинный документ вводят дольше. Если сессия закончилась посреди формы, введённое
// остаётся в памяти вкладки и возвращается тому же сотруднику в том же разделе той же компании.
import {onUnmounted} from 'vue';
import {N_} from '../i18n/index.js';

const open = new Map(), kept = new Map();
export const RETURNED = {text: N_('Сессия завершилась, но введённое сохранено. Проверьте его и продолжайте.')};

// parts — всё введённое в форме: {имя: ref}. Прежние значения подставляются сразу.
export function useUnfinished(props, name, parts) {
  for (const key of Object.keys(props.restored || {})) parts[key].value = props.restored[key];
  const {owner} = props;
  const copy = () => JSON.parse(JSON.stringify({name, restored: Object.fromEntries(Object.entries(parts).map(([key, part]) => [key, part.value]))}));
  open.set(owner, copy);
  // Прежняя форма закрывается уже после открытия следующей и не должна стереть её запись.
  onUnmounted(() => open.get(owner) === copy && open.delete(owner));
}
// Вызывает приложение перед возвратом на экран входа.
export function keepUnfinished() {
  for (const [owner, form] of open) kept.set(owner, form());
}
export function takeUnfinished(owner) {
  const form = kept.get(owner);
  kept.delete(owner);
  return form;
}
