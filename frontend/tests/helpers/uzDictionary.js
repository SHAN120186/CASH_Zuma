// Preloaded into every test process (package.json: node --import … --test).
// On the site the Uzbek dictionary is a separate chunk loaded on demand; tests
// register it up front so setLang('uz') switches synchronously, as before.
import * as uz from '../../src/i18n/uz/index.js';
import {registerDictionary} from '../../src/i18n/index.js';

registerDictionary(uz);
