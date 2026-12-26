// Настоящие экраны «Склад» и «Закупки» со всеми вложенными компонентами и придуманный сервер для них.
import {compileComponent, find, settle, text} from './mountVue.js';

const compile = (path, parts) => compileComponent(new URL('../../src/' + path, import.meta.url), parts);
const parts = {'../MoneyInput.vue': await compile('MoneyInput.vue')};
// Вложенный компонент готов раньше того, который его использует.
for (const name of ['Pager', 'DocLine', 'ProductPicker', 'ProductList', 'ProductCard', 'ProductForm', 'ReceiptForm', 'IssueForm', 'CountForm', 'OperationList', 'OperationCard']) {
  parts[`./${name}.vue`] = parts[`../stock/${name}.vue`] = await compile(`stock/${name}.vue`, parts);
}
for (const name of ['OrderList', 'OrderCard', 'OrderForm']) parts[`./${name}.vue`] = await compile(`purchases/${name}.vue`, parts);
export const StockPage = await compile('stock/StockPage.vue', parts);
export const PurchasesPage = await compile('purchases/PurchasesPage.vue', parts);

export const refusal = (status, message) => Object.assign(new Error(message), {status});
export const deferred = () => {let resolve; const promise = new Promise(done => {resolve = done;}); return {promise, resolve};};

// Ответы по ключу «GET /адрес» без параметров. Функция получает вызов, ошибка в ответе — отказ сервера.
export function server(answers) {
  const calls = [];
  async function api(url, options = {}) {
    const [path, query = ''] = url.split('?'), method = options.method || 'GET';
    const call = {key: `${method} ${path}`, query: Object.fromEntries(new URLSearchParams(query)), body: options.body ? JSON.parse(options.body) : null};
    calls.push(call);
    if (!(call.key in answers)) throw new Error('No synthetic answer for ' + call.key);
    const answer = typeof answers[call.key] === 'function' ? await answers[call.key](call) : answers[call.key];
    if (answer instanceof Error) throw answer;
    return structuredClone(answer);
  }
  return {api, calls, answers, last: key => calls.filter(x => x.key === key).at(-1)};
}

export const plain = node => text(node).replace(/\s+/g, ' ').trim();
export const button = (root, label) => find(root, x => x.tag === 'button' && plain(x) === label);
export const line = (root, name) => find(root, x => x.tag === 'section' && x.props['aria-label'] === name);
export const field = (root, label) => {
  const box = find(root, x => x.tag === 'label' && plain(x).startsWith(label));
  return box && find(box, x => ['input', 'select', 'textarea'].includes(x.tag));
};
export async function click(root, label) {
  const target = typeof label === 'string' ? button(root, label) : label;
  if (!target) throw new Error('No button: ' + label);
  if (target.props.disabled) throw new Error('Disabled button: ' + label);
  await target.props.onClick();
  await settle();
}
// Ввод как в браузере: сначала значение, затем события input и change самого поля.
export async function enter(target, value) {
  if (!target || target.props.disabled) throw new Error('No field for ' + value);
  target.props['onUpdate:modelValue'](value);
  await target.props.onInput?.({target: {composing: false}});
  await target.props.onChange?.();
  await settle();
}
export async function enterMoney(target, value) {
  Object.assign(target, {value, selectionStart: value.length});
  target.props.onInput({target, inputType: 'insertText'});
  await settle();
}
export async function submit(root) {
  await find(root, x => x.tag === 'form').props.onSubmit({preventDefault() {}});
  await settle();
}
