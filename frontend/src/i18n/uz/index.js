import budgetImport from './budget_import.js';
import catalogs from './catalogs.js';
// All Uzbek dictionaries. Each section keeps its own file so that work on
// different parts of the interface does not collide; common.js holds the
// shared glossary. Later files never silently replace an earlier translation:
// the dictionary test lists keys translated differently in two files.
import common, {patterns as commonPatterns} from './common.js';
import app, {patterns as appPatterns} from './app.js';
import reports, {patterns as reportsPatterns} from './reports.js';
import overview, {patterns as overviewPatterns} from './overview.js';
import requests, {patterns as requestsPatterns} from './requests.js';
import admin, {patterns as adminPatterns} from './admin.js';
import server, {patterns as serverPatterns} from './server.js';
import counterparties from './counterparties.js';
import cashflowOsv, {patterns as cashflowOsvPatterns} from './cashflow_osv.js';
import bankStatements from './bank_statements.js';
import bankRuleAllocation from './bank_rule_allocation.js';
import bankRequestLinks from './bank_request_links.js';
import cashFunding, {patterns as cashFundingPatterns} from './cash_funding.js';
import companyControls from './company_controls.js';
import treasury, {patterns as treasuryPatterns} from './treasury.js';
import paymentAccount, {patterns as paymentAccountPatterns} from './payment_account.js';
import requestBankMatches from './request_bank_matches.js';
import bankOperationsMove, {patterns as bankOperationsMovePatterns} from './bank_operations_move.js';
import statementPaidRequests from './statement_paid_requests.js';
import newYear from './new_year.js';
import stock, {patterns as stockPatterns} from './stock.js';

export const sources = {budgetImport, catalogs, common, app, reports, overview, requests, admin, server, counterparties, cashflow_osv: cashflowOsv, bank_statements:bankStatements, bank_rule_allocation:bankRuleAllocation, cash_funding:cashFunding,company_controls:companyControls,treasury,payment_account:paymentAccount,request_bank_matches:requestBankMatches,bank_request_links:bankRequestLinks,bank_operations_move:bankOperationsMove,statement_paid_requests:statementPaidRequests,new_year:newYear,stock};
export const entries = Object.assign({}, budgetImport, catalogs, cashflowOsv, counterparties, server, admin, requests, overview, reports, app, common, bankStatements, bankRuleAllocation, cashFunding,companyControls,treasury,paymentAccount,requestBankMatches,bankRequestLinks,bankOperationsMove,statementPaidRequests,newYear,stock);
export const patterns = [...cashflowOsvPatterns, ...commonPatterns, ...appPatterns, ...reportsPatterns,
  ...overviewPatterns, ...requestsPatterns, ...adminPatterns, ...serverPatterns, ...treasuryPatterns, ...paymentAccountPatterns, ...bankOperationsMovePatterns,
  ...cashFundingPatterns, ...stockPatterns];
