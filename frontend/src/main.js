import {createApp} from 'vue';
import App from './App.vue';
import {languageReady} from './i18n/index.js';
import '@fontsource/manrope/cyrillic-400.css';
import '@fontsource/manrope/cyrillic-500.css';
import '@fontsource/manrope/cyrillic-600.css';
import '@fontsource/manrope/cyrillic-700.css';
import '@fontsource/manrope/cyrillic-800.css';
import '@fontsource/manrope/latin-400.css';
import '@fontsource/manrope/latin-500.css';
import '@fontsource/manrope/latin-600.css';
import '@fontsource/manrope/latin-700.css';
import '@fontsource/manrope/latin-800.css';
import './ui.css';
// A saved Uzbek choice loads its dictionary chunk before the first render.
// languageReady never rejects (a failed chunk leaves Russian); a stalled
// download still mounts the page after 10 s and switches when it arrives.
const LANGUAGE_WAIT_MS = 10000;
Promise.race([languageReady, new Promise(resolve => setTimeout(resolve, LANGUAGE_WAIT_MS))])
  .catch(() => {})
  .then(() => createApp(App).mount('#app'));
