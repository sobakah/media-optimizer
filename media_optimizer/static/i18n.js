// The page's texts in other languages. The server puts the catalogue
// (translations/<code>.po, see i18n.py) into the HTML, so it is there before
// anything is drawn. Knows nothing of lyrembed, like i18n.py.
//
// tr('Saved to {path}.', { path }) gives a string. When a value is a piece of
// the page (html`<b>…</b>`), it gives a list for Preact to draw, so a sentence
// stays one text to translate, whatever stands in the middle of it.
const catalogue = read();

// English when the page came without one: right after an update the program
// still running serves the new files, and may not know about catalogues.
function read() {
  try {
    return JSON.parse(document.getElementById('catalogue').textContent);
  } catch {
    return { language: 'en', messages: {}, plural: [] };
  }
}

// The page's language as a browser writes it: "en", "de", "pt-BR".
export const language = catalogue.language;

export function tr(message, values) {
  const found = catalogue.messages[message];
  return fill(found ? found[0] : message, values);
}

// For a text that depends on a number, which is {n} in it.
export function trn(one, many, n, values) {
  const forms = catalogue.messages[one];
  // The rule as a table: the last two digits decide above 200 (i18n.py).
  const form = catalogue.plural[n < 200 ? n : 100 + (n % 100)];
  const text = (forms && forms[form]) || (n === 1 ? one : many);
  return fill(text, { n, ...values });
}

// "a, b and c"
export function listed(names) {
  return new Intl.ListFormat(language === 'en' ? 'en-GB' : language, { type: 'conjunction' }).format(names);
}

function fill(text, values) {
  if (!values) return text;
  const parts = text.split(/\{(\w+)\}/).map((part, i) => (i % 2 ? values[part] ?? `{${part}}` : part));
  return parts.some((part) => typeof part === 'object') ? parts.filter((part) => part !== '') : parts.join('');
}
