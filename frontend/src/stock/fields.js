// Форма, открытая кнопкой, сразу принимает ввод. Браузер сам прокручивает к полю, если форма ниже края экрана.
export const vFirstField = {mounted: form => form.querySelector('select,input,textarea')?.focus()};

// Выбранный в поиске товар появляется новой строкой, и ввод продолжается сразу в ней.
let waiting = false;
export const expectLine = () => { waiting = true; };
export const vNewLine = {mounted(line) {
  if (waiting) line.querySelector('input')?.focus();
  waiting = false;
}};

// Enter, в том числе от сканера штрихкода, переходит к следующему полю. Документ проводят только кнопкой:
// недописанный приход или расход пришлось бы отменять.
export function nextField(event) {
  if (event.defaultPrevented || !['INPUT', 'SELECT'].includes(event.target.tagName)) return;
  event.preventDefault();
  const fields = [...event.currentTarget.elements].filter(x => ['INPUT', 'SELECT', 'TEXTAREA'].includes(x.tagName) && !x.disabled);
  fields[fields.indexOf(event.target) + 1]?.focus();
}
