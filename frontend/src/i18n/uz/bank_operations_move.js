// 2.41.0: «Перенести операции на другой банк» — форма в «Операции», ярлык на скрытой карточке «Банк и касса»
// и ответы сервера (app/bank_account_move.py, app/bank_statement_identity.py).
// Терминология: перенести — o‘tkazish, выписка — ko‘chirma, остаток — qoldiq, сверка — solishtirish.
export default {
  'Перенести операции на другой банк': 'Operatsiyalarni boshqa bankka o‘tkazish',
  'Перенести операции': 'Operatsiyalarni o‘tkazish',
  'Операции перенесены на другой банк. Данные выписок и отчётов обновляются.':
    'Operatsiyalar boshqa bankka o‘tkazildi. Ko‘chirmalar va hisobotlar ma’lumotlari yangilanmoqda.',
  // Журнал (действия).
  'Операции перенесены на другой банк': 'Operatsiyalar boshqa bankka o‘tkazildi',
  'Перенос остатка на другой банк': 'Qoldiqni boshqa bankka o‘tkazish',
  'Выписка перенесена на другой банк': 'Ko‘chirma boshqa bankka o‘tkazildi',
  'Оплата перенесена на другой банк': 'To‘lov boshqa bankka o‘tkazildi',
  'Поступление перенесено на другой банк': 'Tushum boshqa bankka o‘tkazildi',
  'Операции, выписки и документы старого банка с выбранной даты перейдут на новый банк. Остаток старого банка на конец предыдущего дня перейдёт одной внутренней операцией; начальные остатки счетов не меняются.':
    'Eski bankning tanlangan sanadan boshlab operatsiyalari, ko‘chirmalari va hujjatlari yangi bankka o‘tadi. Eski bankning oldingi kun oxiridagi qoldig‘i bitta ichki operatsiya bilan o‘tadi; hisoblarning boshlang‘ich qoldiqlari o‘zgarmaydi.',
  'Операции с даты (включительно)': 'Operatsiyalar sanadan boshlab (shu kun ham)',
  'Сверить остаток на конец дня': 'Qoldiqni kun oxiriga solishtirish',
  'Остаток по банку на конец дня': 'Kun oxiridagi bank qoldig‘i',
  'Проверить перенос': 'O‘tkazishni tekshirish',
  'Перенос пока невозможен': 'Hozircha o‘tkazib bo‘lmaydi',
  'Согласен: выписка старого банка перестанет сходиться с учётом (карточка скрыта, оплат с неё нет)':
    'Roziman: eski bank ko‘chirmasi hisob bilan mos kelmay qoladi (kartochka yashirilgan, undan to‘lovlar yo‘q)',
  'Переносить нечего: операций, выписок, заявок и остатка старого банка с этой даты нет.':
    'O‘tkazadigan narsa yo‘q: eski bankda bu sanadan boshlab operatsiyalar, ko‘chirmalar, arizalar va qoldiq yo‘q.',
  'Остаток старого банка': 'Eski bank qoldig‘i',
  '{amount} переходит на «{account}» датой {date}.': '{amount} «{account}» hisobiga {date} sanasi bilan o‘tadi.',
  'Что переносится': 'Nima o‘tkaziladi',
  'Операций: {count}': 'Operatsiyalar: {count}',
  'Поступления': 'Tushumlar',
  'Расходы': 'Xarajatlar',
  'Переводы': 'O‘tkazmalar',
  'Даты операций: {from} — {to}': 'Operatsiyalar sanalari: {from} — {to}',
  'Выписок: {count}, строк: {lines}': 'Ko‘chirmalar: {count}, satrlar: {lines}',
  'Оплаченных заявок: {count}': 'To‘langan arizalar: {count}',
  'Утверждённых неоплаченных заявок: {count}': 'Tasdiqlangan, to‘lanmagan arizalar: {count}',
  'Полученных поступлений: {count}': 'Olingan tushumlar: {count}',
  'Получений наличных: {fundings}, конвертаций: {conversions}': 'Naqd pul olishlar: {fundings}, konvertatsiyalar: {conversions}',
  'Новых расходов: {count}': 'Yangi xarajatlar: {count}',
  // 2.41.1: переносимые списания «Не распределено» закрываются заявками после переноса.
  'После переноса откройте «Закрыть оплаченные по выпискам»: списаний «Не распределено» среди переносимых — {count}.':
    'O‘tkazgandan keyin «Ko‘chirmalar bo‘yicha to‘langanlarni yopish»ni oching: o‘tkaziladiganlar orasida «Taqsimlanmagan» yechib olishlar — {count}.',
  '{number}: списание уже учтено выпиской (операция № {ids}) — после переноса закройте заявку по выписке.':
    '{number}: yechib olish ko‘chirmada allaqachon hisobga olingan (operatsiya № {ids}) — o‘tkazgandan keyin arizani ko‘chirma bo‘yicha yoping.',
  'Остаются на месте (взаимно погашены): {count}': 'Joyida qoladi (o‘zaro yopilgan): {count}',
  'Операция № {id} от {date}: {amount}': '{date} sanadagi № {id} operatsiya: {amount}',
  'Обратите внимание: {count}': 'E’tibor bering: {count}',
  'Остатки по учёту': 'Hisob bo‘yicha qoldiqlar',
  'Счёт и день': 'Hisob va kun',
  'До переноса': 'O‘tkazishdan oldin',
  'После переноса': 'O‘tkazishdan keyin',
  'с даты переноса': 'o‘tkazish sanasidan',
  'сегодня': 'bugun',
  'Сверка с банком на конец {date}': '{date} kun oxiriga bank bilan solishtirish',
  'По банку: {amount}': 'Bank bo‘yicha: {amount}',
  'По учёту после переноса: {amount}': 'O‘tkazishdan keyin hisob bo‘yicha: {amount}',
  'Не проведено в выписках: строк {count} на {amount}': 'Ko‘chirmalarda hisobga olinmagan: {count} satr, {amount}',
  'По выписке на этот день: {amount}': 'Shu kunga ko‘chirma bo‘yicha: {amount}',
  'Сходится с банком.': 'Bank bilan mos keladi.',
  'Разница: {amount}': 'Farq: {amount}',
  'По выписке {statement}, введено {bank}: разница {difference}': 'Ko‘chirma bo‘yicha {statement}, kiritilgani {bank}: farq {difference}',
  'Обновите страницу: карточка старого банка ещё не скрыта в списке счетов.':
    'Sahifani yangilang: eski bank kartochkasi hisoblar ro‘yxatida hali yashirilmagan.',
  'Учёт совпадёт с банком, когда непроведённые строки выписок будут проведены.':
    'Ko‘chirmalarning hisobga olinmagan satrlari o‘tkazilgach, hisob bank bilan mos keladi.',
  'Доступно на новом счёте на {date}: было {before}, станет {after}.': 'Yangi hisobda {date} sanaga mavjud: {before} edi, {after} bo‘ladi.',
  'На новом счёте не хватает денег под утверждённые заявки. Перенос это не запрещает.':
    'Yangi hisobda tasdiqlangan arizalar uchun pul yetarli emas. O‘tkazish buni taqiqlamaydi.',
  'Выписки: {count}': 'Ko‘chirmalar: {count}',
  'Выписка № {id} за {from} — {to}': '{from} — {to} davridagi № {id} ko‘chirma',
  'переходит на новый банк': 'yangi bankka o‘tadi',
  'было': 'edi',
  'станет': 'bo‘ladi',
  'сходится полностью': 'to‘liq mos keladi',
  'сходится, есть непроведённые строки': 'mos keladi, hisobga olinmagan satrlar bor',
  'не сходится': 'mos kelmaydi',
  'Проверил: перенести операции на новый банк': 'Tekshirdim: operatsiyalarni yangi bankka o‘tkazish',
  'Не удалось проверить перенос.': 'O‘tkazishni tekshirib bo‘lmadi.',
  'Не удалось подтвердить перенос.': 'O‘tkazishni tasdiqlab bo‘lmadi.',
  'Операции перенесены на «{account}»: операций {ledger}, выписок {statements}.':
    'Operatsiyalar «{account}» hisobiga o‘tkazildi: operatsiyalar {ledger}, ko‘chirmalar {statements}.',
  'Остаток {amount} перенесён датой {date}.': '{amount} qoldiq {date} sanasi bilan o‘tkazildi.',
  'Теперь закройте оплаченные заявки: «Закрыть оплаченные по выпискам».':
    'Endi to‘langan arizalarni yoping: «Ko‘chirmalar bo‘yicha to‘langanlarni yopish».',
  'Ответ о переносе не получен. Проверьте перенос заново перед повтором.':
    'O‘tkazish haqida javob olinmadi. Qayta urinishdan oldin o‘tkazishni yana tekshiring.',

  // Дата переноса остатка.
  'Дата — сам день переноса: выписки старого банка до этой даты продолжают сходиться с учётом.':
    'Sana — o‘tkazish kunining o‘zi: eski bankning shu sanagacha bo‘lgan ko‘chirmalari hisob bilan mos kelishda davom etadi.',
  'Дата — накануне дня переноса: первая переносимая выписка начинается с даты переноса, и её начальный остаток должен включать перенесённый остаток.':
    'Sana — o‘tkazish kunidan bir kun oldin: o‘tkaziladigan birinchi ko‘chirma o‘tkazish sanasidan boshlanadi va uning boshlang‘ich qoldig‘i o‘tkazilgan qoldiqni o‘z ichiga olishi kerak.',
  'Повторный перенос: остаток, появившийся на старом банке после прошлого переноса, уходит той же датой.':
    'Takroriy o‘tkazish: oldingi o‘tkazishdan keyin eski bankda paydo bo‘lgan qoldiq o‘sha sana bilan o‘tadi.',
  'Остатка на старом банке нет: операция переноса остатка не создаётся.':
    'Eski bankda qoldiq yo‘q: qoldiqni o‘tkazish operatsiyasi yaratilmaydi.',
  // 2.41.2: «без переноса остатка» — остаток старого банка остаётся на нём.
  'Не переносить остаток старого банка (по выписке нового банка остаток на дату переноса другой)':
    'Eski bank qoldig‘ini o‘tkazmaslik (yangi bank ko‘chirmasi bo‘yicha o‘tkazish sanasidagi qoldiq boshqacha)',
  'Остаток {amount} остаётся на «{old}».': '{amount} qoldiq «{old}» hisobida qoladi.',
  'Остаток не переносится: старый банк сохраняет остаток на конец дня перед датой переноса, новый банк получает только операции с этой даты.':
    'Qoldiq o‘tkazilmaydi: eski bank o‘tkazish sanasidan oldingi kun oxiridagi qoldig‘ini saqlaydi, yangi bankka faqat shu sanadan boshlab operatsiyalar o‘tadi.',
  'Остаток старого банка на конец {date} — {amount} {currency} — остаётся на «{account}»: перенос остатка не проводится, с даты переноса старый банк показывает этот же остаток.':
    'Eski bankning {date} kun oxiridagi qoldig‘i — {amount} {currency} — «{account}» hisobida qoladi: qoldiq o‘tkazilmaydi, o‘tkazish sanasidan boshlab eski bank xuddi shu qoldiqni ko‘rsatadi.',
  'В выписках старого банка до {cutoff} не учтены поступления: {count} на {amount} {currency}. Без переноса остатка их деньги остаются на старом банке.':
    'Eski bank ko‘chirmalarida {cutoff} gacha tushumlar hisobga olinmagan: {count} ta, {amount} {currency}. Qoldiq o‘tkazilmagani uchun ularning puli eski bankda qoladi.',
  'Учёт нового банка начат {opening}, а операции переносятся с {date}. Перенесите дату начала учёта «{target}» в «Банк и касса» (директор или финансовый директор).':
    'Yangi bank hisobi {opening} dan boshlangan, operatsiyalar esa {date} sanadan boshlab o‘tkaziladi. «{target}» hisobining boshlanish sanasini «Bank va kassa» bo‘limida o‘zgartiring (direktor yoki moliya direktori).',
  'Первый перенос операций этого банка проведён без переноса остатка. Повторный перенос — в том же режиме: отметьте «Не переносить остаток старого банка».':
    'Bu bank operatsiyalari birinchi marta qoldiqsiz o‘tkazilgan. Takroriy o‘tkazish — xuddi shu tartibda: «Eski bank qoldig‘ini o‘tkazmaslik» belgisini qo‘ying.',
  'Первый перенос операций этого банка проведён с переносом остатка. Повторный перенос — в том же режиме: снимите отметку «Не переносить остаток старого банка».':
    'Bu bank operatsiyalari birinchi marta qoldiq bilan birga o‘tkazilgan. Takroriy o‘tkazish — xuddi shu tartibda: «Eski bank qoldig‘ini o‘tkazmaslik» belgisini olib tashlang.',
  'Переносить нечего: операций, выписок и заявок старого банка с этой даты нет. Его остаток остаётся на нём.':
    'O‘tkazadigan narsa yo‘q: eski bankda bu sanadan boshlab operatsiyalar, ko‘chirmalar va arizalar yo‘q. Uning qoldig‘i o‘zida qoladi.',

  // Блокеры и предупреждения (шаблоны совпадают с сервером).
  'Перевод между старым и новым банком (операция № {id} от {date}) стал бы переводом на тот же счёт. Удалите его (администратор) до переноса.':
    'Eski va yangi bank o‘rtasidagi o‘tkazma ({date} sanadagi № {id} operatsiya) o‘sha hisobning o‘ziga o‘tkazmaga aylanib qoladi. O‘tkazishdan oldin uni o‘chiring (administrator).',
  'На новом банке уже есть операция с документом «{reference}» (операция № {id}). Похоже на повторную загрузку: проверьте выписки нового банка.':
    'Yangi bankda «{reference}» hujjatli operatsiya allaqachon bor (operatsiya № {id}). Takroriy yuklashga o‘xshaydi: yangi bank ko‘chirmalarini tekshiring.',
  'Черновик выписки № {id} за {start} — {end} заходит на дату переноса. Подтвердите или удалите черновик.':
    '{start} — {end} davridagi № {id} ko‘chirma qoralamasi o‘tkazish sanasiga to‘g‘ri keladi. Qoralamani tasdiqlang yoki o‘chiring.',
  'Выписка № {id} за {start} — {end} пересекает дату переноса {cutoff}. Её удаляет администратор; затем загрузите файлы до и после этой даты отдельно.':
    '{start} — {end} davridagi № {id} ko‘chirma {cutoff} o‘tkazish sanasini kesib o‘tadi. Uni administrator o‘chiradi; so‘ng shu sanagacha va undan keyingi fayllarni alohida yuklang.',
  'Удалённая выписка № {id} пересекает дату переноса и остаётся на старом банке.':
    'O‘chirilgan № {id} ko‘chirma o‘tkazish sanasini kesib o‘tadi va eski bankda qoladi.',
  'Файл выписки № {id} уже загружен на новый банк (выписка № {other}).':
    '№ {id} ko‘chirma fayli yangi bankka allaqachon yuklangan (№ {other} ko‘chirma).',
  'Строка {line} выписки № {batch} связана с операцией № {ledger} по другую сторону даты переноса. Сначала исправьте эту связь.':
    '№ {batch} ko‘chirmaning {line}-satri o‘tkazish sanasining boshqa tomonidagi № {ledger} operatsiya bilan bog‘langan. Avval bu bog‘lanishni tuzating.',
  '{document} № {id} связан с операциями по обе стороны даты переноса. Сначала завершите или отмените его.':
    '{document} № {id} o‘tkazish sanasining ikkala tomonidagi operatsiyalar bilan bog‘langan. Avval uni yakunlang yoki bekor qiling.',
  'Получение наличных': 'Naqd pul olish',
  'Конвертация': 'Konvertatsiya',
  'Прежняя конвертация': 'Avvalgi konvertatsiya',
  'Документ операции': 'Operatsiya hujjati',
  'Прежняя конвертация № {id} не завершена. Завершите или отмените её до переноса.':
    'Avvalgi № {id} konvertatsiya yakunlanmagan. O‘tkazishdan oldin uni yakunlang yoki bekor qiling.',
  'В выписке старого банка № {batch} за {start} — {end} не учтено списание {amount} {currency} от {date}. Закройте его до переноса: «Закрыть оплаченные по выпискам», сопоставление или распределение.':
    'Eski bankning {start} — {end} davridagi № {batch} ko‘chirmasida {date} sanadagi {amount} {currency} yechib olish hisobga olinmagan. O‘tkazishdan oldin uni yoping: «Ko‘chirmalar bo‘yicha to‘langanlarni yopish», solishtirish yoki taqsimlash.',
  'В выписке старого банка № {batch} за {start} — {end} не учтено списание {amount} {currency} от {date} по заявке {number}, которая уже на другом банке. Перенос операций его не закроет: финансовый директор возвращает заявку на старый банк и сопоставляет её там.':
    'Eski bankning {start} — {end} davridagi № {batch} ko‘chirmasida {date} sanadagi {amount} {currency} yechib olish hisobga olinmagan, u allaqachon boshqa bankdagi {number} ariza bo‘yicha. Operatsiyalarni o‘tkazish uni yopmaydi: moliya direktori arizani eski bankka qaytaradi va uni o‘sha yerda solishtiradi.',
  'В выписке старого банка № {batch} за {start} — {end} не учтено списание {amount} {currency} от {date}, похожее на оплату заявки другого банка компании. Перенос операций его не закроет: финансовый директор возвращает заявку на старый банк и сопоставляет её там.':
    'Eski bankning {start} — {end} davridagi № {batch} ko‘chirmasida {date} sanadagi {amount} {currency} yechib olish hisobga olinmagan, u kompaniyaning boshqa bankidagi ariza to‘loviga o‘xshaydi. Operatsiyalarni o‘tkazish uni yopmaydi: moliya direktori arizani eski bankka qaytaradi va uni o‘sha yerda solishtiradi.',
  'В выписках старого банка до {cutoff} не учтены поступления: {count} на {amount} {currency}. После их проведения повторите перенос.':
    'Eski bank ko‘chirmalarida {cutoff} gacha tushumlar hisobga olinmagan: {count} ta, {amount} {currency}. Ular o‘tkazilgach, o‘tkazishni takrorlang.',
  'Остаток старого банка на конец {date} отрицательный: {amount} {currency}. Перенос невозможен.':
    'Eski bankning {date} kun oxiridagi qoldig‘i manfiy: {amount} {currency}. O‘tkazib bo‘lmaydi.',
  'Учёт нового банка начат {opening}, а остаток переносится на {date}. Перенесите дату начала учёта «{target}» в «Банк и касса» (директор или финансовый директор).':
    'Yangi bank hisobi {opening} dan boshlangan, qoldiq esa {date} sanaga o‘tkaziladi. «{target}» hisobining boshlanish sanasini «Bank va kassa» bo‘limida o‘zgartiring (direktor yoki moliya direktori).',
  'На старом банке есть утверждённые заявки, которые вам не видны: {count}. Перенос проводит сотрудник, который видит все заявки.':
    'Eski bankda siz ko‘rmaydigan tasdiqlangan arizalar bor: {count}. O‘tkazishni barcha arizalarni ko‘radigan xodim bajaradi.',
  'На старом банке остались черновики, заявки на согласовании или на доработке: {count}. Их счёт не меняется.':
    'Eski bankda qoralamalar, kelishuvdagi yoki qayta ishlashdagi arizalar qoldi: {count}. Ularning hisobi o‘zgarmaydi.',
  'На старом банке ожидаются поступления: {count}. Их счёт не меняется.': 'Eski bankda tushumlar kutilmoqda: {count}. Ularning hisobi o‘zgarmaydi.',
  'Получение наличных через старый банк ещё не проведено: {count}. Его счёт не меняется.':
    'Eski bank orqali naqd pul olish hali o‘tkazilmagan: {count}. Uning hisobi o‘zgarmaydi.',
  'Заявки, переведённые в валюту со счёта старого банка: {count}. Их сумовой счёт не меняется.':
    'Eski bank hisobidan valyutaga o‘tkazilgan arizalar: {count}. Ularning so‘m hisobi o‘zgarmaydi.',
  'На новом банке уже есть операции с {date}: {count}. Проверьте, что они не повторяют операции старого банка.':
    'Yangi bankda {date} dan boshlab operatsiyalar allaqachon bor: {count}. Ular eski bank operatsiyalarini takrorlamasligini tekshiring.',
  'На новом банке уже есть подтверждённые выписки с {date}: {count}.': 'Yangi bankda {date} dan boshlab tasdiqlangan ko‘chirmalar allaqachon bor: {count}.',
  'Остаток «{account}» уже отрицательный на {date}: {amount} {currency}.': '«{account}» qoldig‘i {date} sanada allaqachon manfiy: {amount} {currency}.',
  'Выписка старого банка № {id} заканчивается {date} — в день переноса остатка. Если продолжить, она перестанет сходиться с учётом (карточка скрыта, оплат с неё нет). Отметьте согласие или загрузите выписки так, чтобы первая выписка нового периода начиналась позже {cutoff}.':
    'Eski bankning № {id} ko‘chirmasi {date} sanada — qoldiq o‘tkaziladigan kunda tugaydi. Davom etsangiz, u hisob bilan mos kelmay qoladi (kartochka yashirilgan, undan to‘lovlar yo‘q). Roziligingizni belgilang yoki ko‘chirmalarni yangi davrning birinchi ko‘chirmasi {cutoff} dan keyin boshlanadigan qilib yuklang.',
  'Заявка {number} не переносится: {reasons}': '{number} ariza o‘tkazilmaydi: {reasons}',
  'Проверка остатков по дням не сошлась на {date}. Перенос не проведён.': 'Kunlik qoldiqlar tekshiruvi {date} sanada mos kelmadi. O‘tkazish bajarilmadi.',
  'После переноса остаток «{account}» на {date} станет отрицательным: {amount} {currency}.':
    'O‘tkazishdan keyin «{account}» qoldig‘i {date} sanada manfiy bo‘ladi: {amount} {currency}.',
  'Выписки счёта {number} не могут быть на «{account}»: {detail}': '{number} hisob ko‘chirmalari «{account}» hisobida bo‘la olmaydi: {detail}',
  'После переноса выписка № {id} за {start} — {end} перестанет сходиться с учётом.':
    'O‘tkazishdan keyin {start} — {end} davridagi № {id} ko‘chirma hisob bilan mos kelmay qoladi.',
  'Выписки нового банка показывают разные остатки на {date}: {values}.': 'Yangi bank ko‘chirmalari {date} sanada turli qoldiqlarni ko‘rsatadi: {values}.',
  'Остаток по учёту нового банка на конец {date} с учётом непроведённых строк выписок — {expected} {currency}, а по банку — {bank} {currency}. Разница {difference} {currency}.':
    'Yangi bankning {date} kun oxiridagi hisob qoldig‘i ko‘chirmalarning hisobga olinmagan satrlari bilan — {expected} {currency}, bank bo‘yicha esa — {bank} {currency}. Farq {difference} {currency}.',
  'Остаток по выписке нового банка на конец {date} — {statement} {currency}, а введено {bank} {currency}.':
    'Yangi bank ko‘chirmasi bo‘yicha {date} kun oxiridagi qoldiq — {statement} {currency}, kiritilgani esa {bank} {currency}.',

  // 2.41.3: связь с выпиской нового банка, начальный остаток нового банка и черновики-копии на старом банке.
  // Проверка 2.41.3: подзаголовок по отметкам, новые операции приведения остатка, освобождённые строки.
  'Операции, выписки и документы старого банка с выбранной даты перейдут на новый банк.':
    'Eski bankning tanlangan sanadan boshlab operatsiyalari, ko‘chirmalari va hujjatlari yangi bankka o‘tadi.',
  'Остаток старого банка остаётся на нём.': 'Eski bank qoldig‘i o‘zida qoladi.',
  'Остаток старого банка на конец предыдущего дня перейдёт одной внутренней операцией.':
    'Eski bankning oldingi kun oxiridagi qoldig‘i bitta ichki operatsiya bilan o‘tadi.',
  'Начальный остаток нового банка станет равным остатку его выписки на дату переноса.':
    'Yangi bankning boshlang‘ich qoldig‘i o‘tkazish sanasidagi ko‘chirma qoldig‘iga teng bo‘ladi.',
  'Начальные остатки счетов не меняются.': 'Hisoblarning boshlang‘ich qoldiqlari o‘zgarmaydi.',
  'Отметка изменена: проверьте перенос заново.': 'Belgi o‘zgartirildi: o‘tkazishni qaytadan tekshiring.',
  'Проведено строк выписки нового банка: поступлений {incomes}, списаний {expenses}.':
    'Yangi bank ko‘chirmasining satrlari o‘tkazildi: tushumlar {incomes}, yechib olishlar {expenses}.',
  'Новых поступлений: {count}': 'Yangi tushumlar: {count}',
  'Новые операции по выписке нового банка': 'Yangi bank ko‘chirmasi bo‘yicha yangi operatsiyalar',
  'Загрузка не провела эти строки из-за другого начального остатка; после его приведения перенос проведёт их по правилам загрузки. Это новые операции учёта.':
    'Yuklash bu satrlarni boshqa boshlang‘ich qoldiq sababli o‘tkazmagan; qoldiq moslashtirilgach, o‘tkazish ularni yuklash qoidalari bo‘yicha o‘tkazadi. Bular hisobning yangi operatsiyalari.',
  'поступлений {incomes} на {credit}; расходов {expenses}, комиссий {fees}, процентов {interest} на {debit}':
    'tushumlar {incomes}, jami {credit}; xarajatlar {expenses}, komissiyalar {fees}, foizlar {interest}, jami {debit}',
  'связано с операциями: {count}': 'operatsiyalar bilan bog‘landi: {count}',
  'Строки, которые больше не повторяют ручные операции (их операции связаны с другими строками): {count}. Их проведёт «Повторная проверка выписки».':
    'Endi qo‘lda kiritilgan operatsiyalarni takrorlamaydigan satrlar (ularning operatsiyalari boshqa satrlar bilan bog‘langan): {count}. Ularni ko‘chirmani qayta tekshirish o‘tkazadi.',
  'второй счёт перевода': 'o‘tkazmaning ikkinchi hisobi',
  'Ручная операция, которую повторяла строка, связана при переносе с другой строкой выписки: проведите строку повторной проверкой выписки.':
    'Satr takrorlagan qo‘lda kiritilgan operatsiya o‘tkazishda ko‘chirmaning boshqa satri bilan bog‘landi: satrni ko‘chirmani qayta tekshirish orqali o‘tkazing.',
  'Связать с выпиской нового банка': 'Yangi bank ko‘chirmasi bilan bog‘lash',
  'Привести начальный остаток «{new}» к выписке: {old} → {new_value}':
    '«{new}» boshlang‘ich qoldig‘ini ko‘chirmaga moslash: {old} → {new_value}',
  'Удалить черновики-копии выписки на старом банке: {count}': 'Eski bankdagi ko‘chirma nusxa-qoralamalarini o‘chirish: {count}',
  'Связь с выпиской нового банка': 'Yangi bank ko‘chirmasi bilan bog‘lanish',
  'Связано со строками выписки: {count}, даты исправлены: {dates}.':
    'Ko‘chirma satrlari bilan bog‘landi: {count}, sanalar tuzatildi: {dates}.',
  'Снятий наличных: {count}.': 'Naqd pul olishlar: {count}.',
  'Связи: {count}': 'Bog‘lanishlar: {count}',
  '{old} → {new}': '{old} → {new}',
  'строка {line} выписки № {batch}': '№ {batch} ko‘chirmaning {line}-satri',
  'Строка {line} выписки № {batch}': '№ {batch} ko‘chirmaning {line}-satri',
  'Не связаны перенесённые операции: {count}': 'O‘tkazilgan operatsiyalar bog‘lanmadi: {count}',
  'Строки выписки нового банка, которые нужно сопоставить вручную: {count}':
    'Yangi bank ko‘chirmasining qo‘lda solishtirish kerak bo‘lgan satrlari: {count}',
  'Начальный остаток нового банка': 'Yangi bankning boshlang‘ich qoldig‘i',
  'Начальный остаток «{account}»: {before} → {after}.': '«{account}» boshlang‘ich qoldig‘i: {before} → {after}.',
  'По выписке № {id}: остаток банка на начало {date} — {amount}.':
    '№ {id} ko‘chirma bo‘yicha: {date} boshidagi bank qoldig‘i — {amount}.',
  'Удаляются черновики-копии выписки на старом банке: {count}': 'Eski bankdagi ko‘chirma nusxa-qoralamalari o‘chiriladi: {count}',
  'Черновик № {id} за {from} — {to}, строк: {lines}': '{from} — {to} davridagi № {id} qoralama, satrlar: {lines}',
  'Удалено черновиков-копий: {count}.': 'Nusxa-qoralamalar o‘chirildi: {count}.',
  'по номеру CF': 'CF raqami bo‘yicha',
  'по номеру документа': 'hujjat raqami bo‘yicha',
  'Подтверждённая связь {number}: {detail}': 'Tasdiqlangan {number}-bog‘lanish: {detail}',
  'Пробный перенос остановлен базой данных: повтор номера документа или связи. Перенос невозможен, пока повтор не разобран.':
    'Sinov o‘tkazishi maʼlumotlar bazasi tomonidan to‘xtatildi: hujjat raqami yoki bog‘lanish takrorlangan. Takror hal qilinmaguncha o‘tkazish mumkin emas.',
  'Подтверждённые связи проводятся только вместе с отметкой «Связать с выпиской нового банка».':
    'Tasdiqlangan bog‘lanishlar faqat «Yangi bank ko‘chirmasi bilan bog‘lash» belgisi bilan birga o‘tkaziladi.',
  'связь подтверждена человеком': 'bog‘lanish xodim tomonidan tasdiqlangan',
  'Подтверждённые связи: {count}. Сумма строк банка равна сумме операций.':
    'Tasdiqlangan bog‘lanishlar: {count}. Bank qatorlari summasi operatsiyalar summasiga teng.',
  'Связь {number}: операции № {rows} — строки {lines} выписки № {batch}, {amount}':
    '{number}-bog‘lanish: № {rows} operatsiyalar — № {batch} ko‘chirmaning {lines} qatorlari, {amount}',
  'Сумма операции № {id} исправлена по банку: {old} → {new}':
    '№ {id} operatsiya summasi bank bo‘yicha tuzatildi: {old} → {new}',
  'по сумме и дате': 'summa va sana bo‘yicha',
  'нужно сопоставить вручную': 'qo‘lda solishtirish kerak',
  'нет строки в выписке': 'ko‘chirmada satr yo‘q',
  'дата банка в другом месяце': 'bank sanasi boshqa oyda',
  'заявка не оплачена или уже связана с выпиской': 'ariza to‘lanmagan yoki ko‘chirma bilan allaqachon bog‘langan',
  'Начальный остаток «{account}» не к чему привести: на новом банке нет подтверждённой выписки, начинающейся {cutoff} или позже.':
    '«{account}» boshlang‘ich qoldig‘ini moslashtiradigan narsa yo‘q: yangi bankda {cutoff} yoki undan keyin boshlanadigan tasdiqlangan ko‘chirma yo‘q.',
  'Начальный остаток «{account}» не меняется: на новом банке есть операции до {cutoff}: {count}.':
    '«{account}» boshlang‘ich qoldig‘i o‘zgarmaydi: yangi bankda {cutoff} gacha operatsiyalar bor: {count}.',
  'Начальный остаток «{account}» не меняется: на новом банке есть подтверждённые выписки до {cutoff}: {count}, они перестали бы сходиться с учётом.':
    '«{account}» boshlang‘ich qoldig‘i o‘zgarmaydi: yangi bankda {cutoff} gacha tasdiqlangan ko‘chirmalar bor: {count}, ular hisob bilan mos kelmay qolardi.',
  'Начальный остаток «{account}» не меняется: учёт нового банка начат {opening}, позже даты переноса {cutoff}.':
    '«{account}» boshlang‘ich qoldig‘i o‘zgarmaydi: yangi bank hisobi {opening} dan, {cutoff} o‘tkazish sanasidan keyin boshlangan.',
  'Выписки нового банка за {date} начинаются с разных остатков: начальный остаток «{account}» не к чему привести.':
    'Yangi bankning {date} sanadagi ko‘chirmalari turli qoldiqlardan boshlanadi: «{account}» boshlang‘ich qoldig‘ini moslashtiradigan narsa yo‘q.',
  'Операция № {id} от {date} повторяет строку {line} выписки № {batch} от {bank_date}, но дата банка в другом месяце: дату операции нужно исправить отдельно (администратор), затем проверьте перенос заново.':
    '{date} sanadagi № {id} operatsiya № {batch} ko‘chirmaning {bank_date} sanadagi {line}-satrini takrorlaydi, lekin bank sanasi boshqa oyda: operatsiya sanasini alohida tuzating (administrator), so‘ng o‘tkazishni qayta tekshiring.',

  // Ответы сервера.
  'Перенести операции могут финансовый директор, директор или расчётный бухгалтер.':
    'Operatsiyalarni moliya direktori, direktor yoki hisob-kitob buxgalteri o‘tkaza oladi.',
  'Для переноса операций нужен доступ к разделам «Заявки» и «Операции» с правом изменения.':
    'Operatsiyalarni o‘tkazish uchun «Arizalar» va «Operatsiyalar» bo‘limlarini o‘zgartirish huquqi kerak.',
  'Операции или счета изменились. Проверьте перенос заново.': 'Operatsiyalar yoki hisoblar o‘zgardi. O‘tkazishni qaytadan tekshiring.',
  'Перенести операции можно только между банковскими счетами.': 'Operatsiyalarni faqat bank hisoblari o‘rtasida o‘tkazish mumkin.',
  'Сначала скройте карточку старого банка в «Банк и касса».': 'Avval «Bank va kassa» bo‘limida eski bank kartochkasini yashiring.',
  'Старый банк в архиве.': 'Eski bank arxivda.',
  'Дата переноса — позже начала учёта старого банка и не позже сегодняшнего дня.':
    'O‘tkazish sanasi — eski bank hisobi boshlanganidan keyin va bugundan kechiktirmay.',
  'День сверки остатка — не раньше даты переноса и не позже сегодняшнего дня.':
    'Qoldiqni solishtirish kuni — o‘tkazish sanasidan oldin emas va bugundan kechiktirmay.',
  'Цепочки переносов не поддерживаются: один из счетов уже участвовал в переносе операций.':
    'O‘tkazishlar zanjiri qo‘llab-quvvatlanmaydi: hisoblardan biri operatsiyalarni o‘tkazishda allaqachon qatnashgan.',
  'Остаток по банку — число с не более чем двумя знаками после запятой.': 'Bank qoldig‘i — verguldan keyin ko‘pi bilan ikki xonali son.',
  'Подтвердите перенос операций.': 'Operatsiyalarni o‘tkazishni tasdiqlang.',
};

export const patterns = [
  // 2.41.3: строка выписки повторяет операцию, внесённую вручную на другом банковском счёте компании.
  [/^Это списание уже внесено вручную на «(.*)» (\d{2}\.\d{2}\.\d{4}) по заявке (CF-\d+): строка оставлена на проверке, чтобы не учесть его дважды\.$/,
    'Bu yechib olish «$1» hisobiga $2 sanada $3 ariza bo‘yicha qo‘lda kiritilgan: ikki marta hisobga olinmasligi uchun satr tekshiruvda qoldirildi.'],
  [/^Это списание уже внесено вручную на «(.*)» (\d{2}\.\d{2}\.\d{4}): строка оставлена на проверке, чтобы не учесть его дважды\.$/,
    'Bu yechib olish «$1» hisobiga $2 sanada qo‘lda kiritilgan: ikki marta hisobga olinmasligi uchun satr tekshiruvda qoldirildi.'],
  [/^Это поступление уже внесено вручную на «(.*)» (\d{2}\.\d{2}\.\d{4}): строка оставлена на проверке, чтобы не учесть его дважды\.$/,
    'Bu tushum «$1» hisobiga $2 sanada qo‘lda kiritilgan: ikki marta hisobga olinmasligi uchun satr tekshiruvda qoldirildi.'],
  [/^Этот перевод уже внесён вручную на «(.*)» (\d{2}\.\d{2}\.\d{4}): строка оставлена на проверке, чтобы не учесть его дважды\.$/,
    'Bu o‘tkazma «$1» hisobiga $2 sanada qo‘lda kiritilgan: ikki marta hisobga olinmasligi uchun satr tekshiruvda qoldirildi.'],
  [/^Операции этого банка уже перенесены на «(.*)» с (\d{2}\.\d{2}\.\d{4})\. Повторный перенос — только на тот же счёт и с той же даты\.$/,
    'Bu bankning operatsiyalari «$1» hisobiga $2 sanadan boshlab allaqachon o‘tkazilgan. Takroriy o‘tkazish — faqat o‘sha hisobga va o‘sha sanadan.'],
  [/^С (\d{2}\.\d{2}\.\d{4}) операции этого счёта ведутся на «(.*)»\. Проведите операцию на новом банке\.$/,
    '$1 dan boshlab bu hisob operatsiyalari «$2» hisobida yuritiladi. Operatsiyani yangi bankda o‘tkazing.'],
  [/^С (\d{2}\.\d{2}\.\d{4}) выписки этого счёта ведутся на «(.*)»\.$/,
    '$1 dan boshlab bu hisob ko‘chirmalari «$2» hisobida yuritiladi.'],
  [/^Период выписки пересекает дату переноса операций (\d{2}\.\d{2}\.\d{4})\. Загрузите выписки до и после этой даты отдельными файлами\.$/,
    'Ko‘chirma davri $1 operatsiyalarni o‘tkazish sanasini kesib o‘tadi. Shu sanagacha va undan keyingi ko‘chirmalarni alohida fayllar bilan yuklang.'],
  [/^Выписка до (\d{2}\.\d{2}\.\d{4}) относится к старому банку «(.*)»\.$/,
    '$1 gacha bo‘lgan ko‘chirma «$2» eski bankiga tegishli.'],
];
