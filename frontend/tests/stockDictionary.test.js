import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {setLang, tx} from '../src/i18n/index.js';

// Каждое сообщение и каждая запись журнала, которые сервер «Склада» и «Закупок» может прислать, есть и на узбекском.
const FILES = ['stock_core', 'stock_api', 'stock_storage', 'stock_models', 'purchases_api'];
// Не сообщения: таблица похожих букв, часть других фраз и назначение платежа, которое сохраняется в заявке.
const NOT_MESSAGES = [/^АВЕЁКМНОРСТУХ$/, /^«Synthetic», серия Synthetic$/, /^Оплата по заказу поставщику № 14 от 31\.05\.2027$/, /^[её]$/];
// Примеры вместо выражений f-строк. Где сервер подставляет одно из нескольких слов, проверяются все.
const SAMPLES = [
  [/^(?:lot_name\(.*|name)$/, ['«Synthetic», серия A1', '«Synthetic»']], [/^expiry_text\(/, ['05.2027', 'без срока']], [/^state$/, ['в карантине', 'заблокирована']],
  [/^(?:qty|money)\(/, ['1500.5']], [/^day_text\(/, ['31.05.2027']], [/^request_number\(/, ['CF-00012']], [/number$|^row\[1\]$/, ['14']], [/unit$/, ['тыс. шт']], [/^exc\.detail$/, ['Количество должно быть больше нуля.']], [/currency$/, ['USD']],
  [/name$|sku$|series$|reference$/, ['Synthetic']],
];

// Литералы Python: комментарии и строки документации пропускаются, соседние литералы склеиваются.
function serverTexts(source) {
  const token = /#[^\n]*|"""[\s\S]*?"""|([a-zA-Z]{0,2})('(?:[^'\\\n]|\\.)*'|"(?:[^"\\\n]|\\.)*")|\s+|[\s\S]/g, texts = [];
  let current = null;
  for (const [whole, prefix, literal] of source.matchAll(token)) {
    if (literal) current = (current || []).concat([{f: /f/i.test(prefix), text: literal.slice(1, -1)}]);
    else if (/\S/.test(whole) && !whole.startsWith('#') && current) {
      texts.push(current);
      current = null;
    }
  }
  return texts.filter(parts => parts.some(part => /[\u0400-\u04ff]/.test(part.text)));
}
function variants(parts) {
  let results = [''];
  for (const {f, text} of parts) {
    for (const piece of f ? text.split(/(\{[^{}]+\})/) : [text]) {
      const expression = f && /^\{(.+)\}$/.exec(piece)?.[1];
      const values = expression ? SAMPLES.find(([check]) => check.test(expression))?.[1] : [piece];
      assert.ok(values, `Добавьте пример значения для {${expression}}`);
      results = results.flatMap(start => values.map(value => start + value));
    }
  }
  return results;
}

test('every server message and journal entry of both sections is translated', () => {
  setLang('uz');
  try {
    const checked = new Set(), missing = [];
    for (const file of FILES) for (const parts of serverTexts(readFileSync(new URL(`../../app/${file}.py`, import.meta.url), 'utf8'))) {
      for (const text of variants(parts)) {
        if (checked.has(text) || NOT_MESSAGES.some(check => check.test(text))) continue;
        checked.add(text);
        if (/[\u0400-\u04ff]/.test(tx(text))) missing.push(`${file}.py: ${text} → ${tx(text)}`);
      }
    }
    assert.deepEqual(missing, []);
    assert.ok(checked.size > 100, `only ${checked.size} texts were found`);
  } finally {
    setLang('ru');
  }
});

test('names, series and numbers typed by people stay as they are inside a translated message', () => {
  setLang('uz');
  try {
    assert.equal(tx('Не хватает товара «Сироп серия 5», серия С-1: на складе 12.5 тыс. шт.'), '«Сироп серия 5» tovari, С-1 seriyasi yetarli emas: omborda 12.5 ming dona.');
    assert.equal(tx('Серия Б7 товара «Мазь» в карантине: отпускать её нельзя.'), '«Мазь» tovarining Б7 seriyasi karantinda: uni berish mumkin emas.');
    assert.equal(tx('Проведённый складской документ не изменяется. Отмените его и проведите новый.'), 'Oʻtkazilgan ombor hujjati oʻzgartirilmaydi. Uni bekor qiling va yangisini oʻtkazing.');
  } finally {
    setLang('ru');
  }
});
