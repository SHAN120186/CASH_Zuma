import {N_} from './i18n/index.js';

// Matches MAX_BYTES in app/bank_statement_parser.py for both upload endpoints.
export function statementSizeError(file) {
  return file?.size > 5 * 1024 * 1024 ? N_('Файл больше 5 МБ.') : '';
}
