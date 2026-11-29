// 2.40.0: «Сменить банк оплаты» — карточка заявки, перенос заявок старого банка и ответы сервера.
export default {
  'Списание уже учтено выпиской нового банка (операция № {ids}): после переноса привяжите его к заявке в «Операции» → выписка → «Заявки, уже оплаченные банком».': 'Yechim yangi bank koʻchirmasida allaqachon hisobga olingan (operatsiya № {ids}): oʻtkazgandan keyin uni arizaga «Operatsiyalar» → koʻchirma → «Bank allaqachon toʻlagan arizalar» boʻlimida bogʻlang.',
  'Сменить банк оплаты': 'To‘lov bankini almashtirish',
  'Сменить банк': 'Bankni almashtirish',
  'Сменён банк оплаты': 'To‘lov banki almashtirildi',
  'Старый банк (карточка скрыта)': 'Eski bank (kartochka yashirilgan)',
  'Старый банк': 'Eski bank',
  'Новый банк': 'Yangi bank',
  'Выберите новый банк.': 'Yangi bankni tanlang.',
  'Укажите причину не короче 10 символов.': 'Kamida 10 belgidan iborat sababni kiriting.',
  'Причина (не короче 10 символов)': 'Sabab (kamida 10 belgi)',
  'Сумма, получатель, статья, дата и согласования не меняются. Меняется только счёт, с которого платят.':
    'Summa, oluvchi, modda, sana va kelishuvlar o‘zgarmaydi. Faqat to‘lov qilinadigan hisob o‘zgaradi.',
  'Резерв заявки перейдёт на новый счёт. Проверьте, что там хватает денег.':
    'Ariza zaxirasi yangi hisobga o‘tadi. U yerda pul yetarli ekanini tekshiring.',
  'Нет действующего банковского счёта в {currency} этой компании.': 'Ushbu kompaniyada {currency} valyutasidagi amaldagi bank hisobi yo‘q.',
  'На новом счёте не хватает денег на {date}: доступно {amount} {currency}.':
    'Yangi hisobda {date} sanaga pul yetarli emas: mavjud {amount} {currency}.',
  'Банк оплаты изменён: «{account}».': 'To‘lov banki almashtirildi: «{account}».',
  'Перенести заявки на другой банк': 'Arizalarni boshqa bankka o‘tkazish',
  'Заявки перенесены на другой банк': 'Arizalar boshqa bankka o‘tkazildi',
  'Утверждённые неоплаченные заявки старого банка перейдут на новый счёт той же валюты. Сумма, получатель, статья, дата и согласования не меняются.':
    'Eski bankdagi tasdiqlangan, to‘lanmagan arizalar shu valyutadagi yangi hisobga o‘tadi. Summa, oluvchi, modda, sana va kelishuvlar o‘zgarmaydi.',
  'Проверить заявки': 'Arizalarni tekshirish',
  'Нет заявок, которые можно перенести на этот банк.': 'Bu bankka o‘tkazish mumkin bo‘lgan arizalar yo‘q.',
  'Перейдут на новый банк: {count}': 'Yangi bankka o‘tadi: {count}',
  'Останутся на старом банке: {count}': 'Eski bankda qoladi: {count}',
  'Почему': 'Sababi',
  'Резерв на новом счёте: было {before}, станет {after} {currency}. Доступно после переноса: {available} {currency}.':
    'Yangi hisobdagi zaxira: {before} edi, {after} {currency} bo‘ladi. O‘tkazishdan keyin mavjud: {available} {currency}.',
  'Проверил список: перенести эти заявки на новый банк': 'Ro‘yxatni tekshirdim: bu arizalarni yangi bankka o‘tkazish',
  'Отметьте, что проверили список заявок.': 'Arizalar ro‘yxatini tekshirganingizni belgilang.',
  'Переносим…': 'O‘tkazilmoqda…',
  'Перенести заявок: {count}': 'Arizalarni o‘tkazish: {count}',
  'Перенесено заявок: {count}.': 'O‘tkazilgan arizalar: {count}.',
  'В выписках нового банка ждут проверки строки: {count}. Проверьте их в «Банк и касса».':
    'Yangi bank ko‘chirmalarida tekshiruvni kutayotgan satrlar: {count}. Ularni «Bank va kassa» bo‘limida tekshiring.',
  // Ответы сервера (app/request_payment_account.py, app/main.py).
  'Сменить банк оплаты могут финансовый директор, директор или расчётный бухгалтер.':
    'To‘lov bankini moliya direktori, direktor yoki hisob-kitob buxgalteri almashtira oladi.',
  'Для смены банка нужен доступ к разделам «Заявки» и «Операции» с правом изменения.':
    'Bankni almashtirish uchun «Arizalar» va «Operatsiyalar» bo‘limlarini o‘zgartirish huquqi kerak.',
  'Сменить банк можно только у заявки с банковского счёта.': 'Bankni faqat bank hisobidagi arizada almashtirish mumkin.',
  'Банк меняется только со старого счёта: сначала скройте карточку старого банка.':
    'Bank faqat eski hisobdan almashtiriladi: avval eski bank kartochkasini yashiring.',
  'Выберите другой банковский счёт.': 'Boshqa bank hisobini tanlang.',
  'Новый счёт должен быть банковским.': 'Yangi hisob bank hisobi bo‘lishi kerak.',
  'Новый счёт принадлежит другой компании.': 'Yangi hisob boshqa kompaniyaga tegishli.',
  'Валюта нового счёта другая.': 'Yangi hisobning valyutasi boshqa.',
  'Новый счёт в архиве.': 'Yangi hisob arxivda.',
  'Карточка нового счёта скрыта: выберите действующий банк.': 'Yangi hisob kartochkasi yashirilgan: amaldagi bankni tanlang.',
  'Банк меняют только у утверждённой неоплаченной заявки.': 'Bank faqat tasdiqlangan, to‘lanmagan arizada almashtiriladi.',
  'Заявка уже на другом счёте.': 'Ariza allaqachon boshqa hisobda.',
  'Плановая дата заявки раньше начала учёта нового счёта.': 'Arizaning reja sanasi yangi hisob bo‘yicha hisob boshlanishidan oldin.',
  'По заявке уже есть операция в учёте.': 'Ariza bo‘yicha hisobda operatsiya allaqachon bor.',
  'Заявка связана со строкой банковской выписки.': 'Ariza bank ko‘chirmasi satri bilan bog‘langan.',
  'Заявка с получением наличных: банк не меняется.': 'Naqd pul olish bilan bog‘liq ariza: bank almashtirilmaydi.',
  'Заявка переведена из сумов в валюту: банк не меняется.': 'Ariza so‘mdan valyutaga o‘tkazilgan: bank almashtirilmaydi.',
  'По заявке есть конвертация валюты: банк не меняется.': 'Ariza bo‘yicha valyuta konvertatsiyasi bor: bank almashtirilmaydi.',
  'Заявка связана с частичной оплатой: банк не меняется.': 'Ariza qisman to‘lov bilan bog‘langan: bank almashtirilmaydi.',
  'В выписке старого банка такое списание ждёт проверки: сопоставьте строку старого банка.':
    'Eski bank ko‘chirmasida shunday yechib olish tekshiruvni kutmoqda: eski bank satrini solishtiring.',
  'Заявки или счета изменились. Проверьте перенос заново.': 'Arizalar yoki hisoblar o‘zgardi. O‘tkazishni qaytadan tekshiring.',
  'Карточка этого банковского счёта скрыта: выберите действующий банк.': 'Bu bank hisobining kartochkasi yashirilgan: amaldagi bankni tanlang.',
};

export const patterns = [
  [/^На новом счёте уже учтено такое списание \(операция #(\d+)\)\. Привяжите его к заявке, а не меняйте банк\.$/,
    'Yangi hisobda shunday yechib olish allaqachon hisobga olingan (operatsiya #$1). Bankni almashtirmang, uni arizaga bog‘lang.'],
];
