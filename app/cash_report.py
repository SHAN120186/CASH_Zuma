"""Management cash flow, single-currency actuals and independently entered monthly plans."""
from .category_catalog import catalog
import json
from datetime import date
from sqlalchemy import select
from .db import Account, Category, Ledger, CashPlan, PlanNote, Setting
from .services import effective_cashflows, money

ACTIVITIES = {'operating':'Операционная деятельность', 'investing':'Инвестиционная деятельность', 'financing':'Финансовая деятельность'}
# Fact-only technical rows: unknown bank movements and currency conversion legs.
# They change single-currency cash, but have no plan or budget of their own.
TECHNICAL_ACTIVITIES = ('unclassified', 'conversion')

def expense_plan_summary(s, month, currency, company_id, scenario='A', as_of=None):
    """Known expense amounts and completeness of the same rows as Cash Flow.

    Income categories can also have an expense direction in a recorded flow or
    another month's plan. Those rows remain visible in the annual report, so
    they also need an explicit monthly amount (including zero) for a full plan.
    """
    year=int(month[:4]);cutoff=as_of or date(year,12,31)
    all_categories=catalog(s,company_id,include_retired=True)
    categories=[c for c,retired in all_categories if not retired and c.activity not in TECHNICAL_ACTIVITIES]
    category_ids={c.id for c,_ in all_categories if c.activity not in TECHNICAL_ACTIVITIES}
    keys={f'{c.id}:out' for c in categories if c.type!='income'}
    accounts=select(Account.id).where(Account.company_id==company_id,Account.currency==currency)
    expense_categories=s.scalars(effective_cashflows(s).where(
        Ledger.account_id.in_(accounts),Ledger.date<=cutoff,Ledger.kind=='out'
    ).with_only_columns(Ledger.category_id).distinct())
    keys.update(f'{cid}:out' for cid in expense_categories if cid in category_ids)
    payload={}
    for p in s.scalars(select(CashPlan).where(
        CashPlan.company_id==company_id,CashPlan.scenario==scenario,CashPlan.currency==currency,
        CashPlan.month>=f'{year}-01',CashPlan.month<=f'{year}-12'
    )):
        values=json.loads(p.payload)
        keys.update(key for key in values if key.endswith(':out') and int(key.split(':')[0]) in category_ids)
        if p.month==month:payload=values
    defined=[payload[key] for key in keys if payload.get(key) is not None]
    known=abs(sum(defined));missing=len(keys)-len(defined)
    complete=bool(keys) and missing==0
    return {'known':known,'total':known if complete else None,'complete':complete,
            'defined_rows':len(defined),'missing_rows':missing}

def report(s, year, currency, company_id, scenario='A', as_of=None):
    accounts = list(s.scalars(select(Account).where(Account.currency == currency, Account.company_id == company_id)))
    aids = {a.id for a in accounts}
    all_categories=catalog(s,company_id,include_retired=True)
    categories=[c for c,_ in all_categories]
    retired_ids={c.id for c,retired in all_categories if retired}
    cutoff=min(as_of,date(year,12,31)) if as_of else date(year,12,31)
    entries = [t for t in s.scalars(effective_cashflows(s).where(Ledger.date <= cutoff)) if t.account_id in aids and t.kind != 'transfer']
    periods = {p.month: p for p in s.scalars(select(CashPlan).where(CashPlan.company_id==company_id,CashPlan.scenario==scenario,CashPlan.currency == currency, CashPlan.month >= f'{year}-01', CashPlan.month <= f'{year}-12'))}
    notes = {f'{n.month}:{n.indicator}':n.note for n in s.scalars(select(PlanNote).where(PlanNote.company_id==company_id,PlanNote.scenario==scenario,PlanNote.currency==currency,PlanNote.month>=f'{year}-01',PlanNote.month<=f'{year}-12'))}
    payloads = [json.loads(periods[f'{year}-{m:02}'].payload) if f'{year}-{m:02}' in periods else {} for m in range(1,13)]
    rows = []
    for c in categories:
        if c.id in retired_ids and not any(t.category_id==c.id for t in entries) and not any(k.startswith(f'{c.id}:') for p in payloads for k in p):continue
        kinds = {('in' if c.type == 'income' else 'out')}
        kinds.update(t.kind for t in entries if t.category_id == c.id)
        kinds.update(k.split(':')[1] for p in payloads for k in p if k.split(':')[0] == str(c.id))
        for kind in sorted(kinds):
            key = f'{c.id}:{kind}'
            actual = [sum((t.amount if kind == 'in' else -t.amount) for t in entries if t.category_id == c.id and t.kind == kind and t.date.year == year and t.date.month == m) for m in range(1,13)]
            plan = [p.get(key) for p in payloads]
            rows.append({'key':key,'category_id':c.id,'category':c.name,'kind':kind,'activity':c.activity,'values':actual,'plan':plan})
    def total(values): return None if not values or any(v is None for v in values) else sum(values)
    net = [sum(r['values'][m] for r in rows) for m in range(12)]
    # The technical, fact-only unallocated category is not a missing budget.
    plan_net = [total([r['plan'][m] for r in rows if r['activity'] not in TECHNICAL_ACTIVITIES]) for m in range(12)]
    # A bank receipt of unknown purpose changes cash, but must not be attributed
    # to operating, investing or financing activity until someone classifies it.
    activities = dict(ACTIVITIES)
    if any(r['activity']=='unclassified' for r in rows):
        activities['unclassified'] = 'Не распределено'
    # Buying currency moves money between currency pockets of the same company:
    # each single-currency report shows its leg in a separate section.
    if any(r['activity']=='conversion' for r in rows):
        activities['conversion'] = 'Конвертация валют'
    groups = [{'activity':key,'name':name,'values':[sum(r['values'][m] for r in rows if r['activity']==key) for m in range(12)],'plan':[total([r['plan'][m] for r in rows if r['activity']==key]) for m in range(12)]} for key,name in activities.items()]
    setting=s.get(Setting,f'company:{company_id}:category_catalog')
    ordered=bool(setting and json.loads(setting.value).get('order'))
    # Display order must not change the underlying IAS 7 classification.
    # Конвертация валют и в едином списке — отдельный раздел, а не поступление или выплата.
    display_groups=[{'activity':kind,'display_kind':kind,'name':name,
        'values':[sum(r['values'][m] for r in rows if r['kind']==kind and r['activity']!='conversion') for m in range(12)],
        'plan':[total([r['plan'][m] for r in rows if r['kind']==kind and r['activity'] not in TECHNICAL_ACTIVITIES]) for m in range(12)]}
        for kind,name in [('in','Поступления'),('out','Выплаты')]
        if any(r['kind']==kind and r['activity']!='conversion' for r in rows)] if ordered else []
    if ordered and 'conversion' in activities:
        display_groups.append({'activity':'conversion','name':activities['conversion'],
            'values':[sum(r['values'][m] for r in rows if r['activity']=='conversion') for m in range(12)],'plan':[None]*12})
    # Opening balances are introduced on their original dates, never as operating income.
    # An account opened after the cut-off date does not exist yet in a report on that date.
    opened=[a for a in accounts if a.opening_date<=cutoff]
    opening=[];closing=[];adjustments=[];plan_opening=[];plan_closing=[]
    for m in range(1,13):
        start=date(year,m,1);end=date(year+1,1,1) if m==12 else date(year,m+1,1)
        prior=sum(t.amount if t.kind=='in' else -t.amount for t in entries if t.date<start)
        base=sum(a.opening for a in opened if a.opening_date<start or a.opening_date==date(year,1,1))
        opening.append(base+prior)
        adjustment=sum(a.opening for a in opened if start<=a.opening_date<end and a.opening_date>date(year,1,1))
        adjustments.append(adjustment)
        closing.append(opening[-1]+net[m-1]+adjustment)
        p=periods.get(f'{year}-{m:02}')
        po=p.opening if p and p.opening is not None else (plan_closing[-1] if plan_closing else None)
        plan_opening.append(po)
        plan_closing.append(po+plan_net[m-1] if po is not None and plan_net[m-1] is not None else None)
    def formatted(values):return [money(v) if v is not None else None for v in values]
    for r in rows+groups+display_groups:
        r['values']=formatted(r['values']);r['plan']=formatted(r['plan'])
    return {'year':year,'currency':currency,'company_id':company_id,'scenario':scenario,'as_of':str(cutoff),'notes':notes,'rows':rows,'groups':groups,'display_groups':display_groups,'totals':formatted(net),'plan_totals':formatted(plan_net),
            'opening':formatted(opening),'closing':formatted(closing),'opening_adjustments':formatted(adjustments),
            'plan_opening':formatted(plan_opening),'plan_closing':formatted(plan_closing),
            'plan_versions':[periods[f'{year}-{m:02}'].version if f'{year}-{m:02}' in periods else 0 for m in range(1,13)],
            'plan_opening_input':[money(periods[f'{year}-{m:02}'].opening) if f'{year}-{m:02}' in periods and periods[f'{year}-{m:02}'].opening is not None else None for m in range(1,13)]}

def export_rows(data):
    rows=[('Остаток на начало',data['opening'],data['plan_opening'])]
    for group in data.get('display_groups') or data['groups']:
        rows.append((group['name'],group['values'],group['plan']))
        for r in data['rows']:
            if ((r['kind']==group['display_kind'] and r['activity']!='conversion') if 'display_kind' in group else r['activity']==group['activity']):
                rows.append((('Поступление · ' if r['kind']=='in' else 'Выплата · ')+r['category'],r['values'],r['plan']))
    if data.get('display_groups'):
        rows.extend((g['name'],g['values'],g['plan']) for g in data['groups'])
    rows.append(('Чистое изменение денег',data['totals'],data['plan_totals']))
    if any(v!='0.00' for v in data['opening_adjustments']):rows.append(('Ввод начальных остатков',data['opening_adjustments'],[None]*12))
    rows.append(('Остаток на конец',data['closing'],data['plan_closing']))
    return rows
