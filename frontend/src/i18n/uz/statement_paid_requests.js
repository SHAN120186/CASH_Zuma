// 2.41.0 «Закрыть оплаченные по выпискам»: все подтверждённые выписки компании за один раз, и ответы сервера.
// Терминология как в bank_request_links.js: привязать / отвязать — bog‘lash / uzish, списание — chiqim,
// выписка — ko‘chirma, сопоставить — moslashtirish, однозначные — bir qiymatli, спорные — munozarali.
export default {
  'Я сверил номер, дату и назначение банковских документов с документами всех выбранных заявок, требующих сверки; подтверждаю привязку без новой проводки': "Tekshiruv talab qiladigan barcha tanlangan arizalar bo'yicha bank hujjatlarining raqami, sanasi va maqsadini ariza hujjatlari bilan solishtirdim; yangi operatsiyasiz bog'lashni tasdiqlayman",
  'Выбрано однозначных: {count}': 'Tanlangan bir qiymatli juftliklar: {count}',
  'Требуют выбора: {count}': 'Tanlash kerak: {count}',
  'Заявка для спорной строки': 'Munozarali satr uchun ariza',
  'Дата или порядок согласования требует проверки.': 'Tasdiqlash sanasi yoki ketma-ketligi tekshirilishi kerak.',
  'Неизвестен порядок списания и согласования. Проверьте документы.': 'Mablag‘ yechilishi va tasdiqlash ketma-ketligi noma’lum. Hujjatlarni tekshiring.',
  'Дата оплаты и согласования совпадает; порядок в течение дня неизвестен.': 'To‘lov va tasdiqlash sanasi bir xil; kun ichidagi ketma-ketlik noma’lum.',
  'Неизвестен порядок списания и согласования': 'Mablag‘ yechilishi va tasdiqlash ketma-ketligi noma’lum',
  'Подтвердите сверку документов для выбранной пары.': 'Tanlangan juftlik uchun hujjatlar solishtirilganini tasdiqlang.',
  'Банк списал деньги раньше утверждения заявки.': 'Bank pulni ariza tasdiqlanishidan oldin yechgan.',
  'Дата утверждения заявки неизвестна. Привязка недоступна.': 'Ariza tasdiqlangan sana noma’lum. Bog‘lash mumkin emas.',
  'Проверка выписки недоступна. Обратитесь к бухгалтеру.': 'Ko‘chirma tekshiruvi mavjud emas. Buxgalterga murojaat qiling.',
  'Проверьте дату и документы перед привязкой.': 'Bog‘lashdan oldin sana va hujjatlarni tekshiring.',
  'Возможное ранее частичное списание. Сверьте документы до оплаты.': 'Oldin qisman mablag‘ yechilgan bo‘lishi mumkin. To‘lashdan oldin hujjatlarni solishtiring.',
  'Номер документа есть в выписке. Сверьте дату, сумму и получателя; совпадение не доказывает повтор.': 'Hujjat raqami ko‘chirmada mavjud. Sana, summa va oluvchini solishtiring; moslik takroriy operatsiyani isbotlamaydi.',
  'Оплата до утверждения заявки. Я сверил номер, дату и назначение банковского документа с документами заявки; подтверждаю привязку без новой проводки': 'To‘lov ariza tasdiqlanishidan oldin amalga oshirilgan. Bank hujjatining raqami, sanasi va maqsadini ariza hujjatlari bilan solishtirdim; yangi operatsiyasiz bog‘lashni tasdiqlayman',
  'Порядок оплаты и утверждения неизвестен: даты совпадают. Я сверил номер, дату и назначение банковского документа с документами заявки; подтверждаю привязку без новой проводки': 'To‘lov va tasdiqlash ketma-ketligi noma’lum: sanalar bir xil. Bank hujjatining raqami, sanasi va maqsadini ariza hujjatlari bilan solishtirdim; yangi operatsiyasiz bog‘lashni tasdiqlayman',
 'Закрыть оплаченные по выпискам': 'Ko‘chirmalar bo‘yicha to‘langanlarni yopish',
 'Проверяются все подтверждённые выписки компании: банк уже списал деньги, а утверждённая заявка ещё ждёт оплаты. Однозначные пары закрываются одним подтверждением, спорные выбираются вручную.':
  'Kompaniyaning barcha tasdiqlangan ko‘chirmalari tekshiriladi: bank pulni allaqachon yechgan, tasdiqlangan ariza esa hali to‘lovni kutmoqda. Bir qiymatli juftliklar bitta tasdiq bilan yopiladi, munozaralilari qo‘lda tanlanadi.',
 'Найти оплаченные заявки': 'Toʻlangan arizalarni topish',
 'Проверить выписки заново': 'Ko‘chirmalarni qayta tekshirish',
 'Не закрыта {number}:': '{number} yopilmadi:',
 'Закрывает заявки расчётный бухгалтер. Здесь видно, какие заявки ждут переноса операций и что уже привязано.':
  'Arizalarni hisob-kitob buxgalteri yopadi. Bu yerda qaysi arizalar operatsiyalar o‘tkazilishini kutayotgani va nima allaqachon bog‘langani ko‘rinadi.',
 'Оплаченных заявок для закрытия не найдено.': 'Yopish uchun to‘langan arizalar topilmadi.',
 'Закрыть сейчас нечего: сначала перенесите операции старого банка («Перенести операции на другой банк»), затем проверьте заново.':
  'Hozir yopadigan narsa yo‘q: avval eski bank operatsiyalarini o‘tkazing («Operatsiyalarni boshqa bankka o‘tkazish»), keyin qayta tekshiring.',
 'Закрыть сейчас нечего. Что сделать с заявками ниже, написано у каждой.':
  'Hozir yopadigan narsa yo‘q. Quyidagi arizalar bilan nima qilish kerakligi har birining yonida yozilgan.',
 'Однозначные: {count}': 'Bir qiymatli: {count}',
 'Как закроется': 'Qanday yopiladi',
 'Совпали: {basis}': 'Mos keldi: {basis}',
 'Остатки не изменятся.': 'Qoldiqlar o‘zgarmaydi.',
 'привязка без новой операции': 'yangi operatsiyasiz bog‘lash',
 'оплата по строке выписки (первый расход)': 'ko‘chirma satri bo‘yicha to‘lov (birinchi xarajat)',
 'номер заявки в назначении': 'to‘lov maqsadidagi ariza raqami',
 'сумма и ИНН получателя': 'summa va oluvchining STIR raqami',
 'сумма, ИНН и плановая дата': 'summa, STIR va reja sanasi',
 'Спорные: выберите заявку вручную': 'Munozarali: arizani qo‘lda tanlang',
 'Какая заявка оплачена этим списанием': 'Bu chiqim bilan qaysi ariza to‘langan',
 'Не выбирать сейчас': 'Hozir tanlamaslik',
 'Причина закрытия (не менее 10 символов)': 'Yopish sababi (kamida 10 ta belgi)',
 'Проверил: эти списания оплатили выбранные заявки. Второго расхода не будет.':
  'Tekshirdim: bu chiqimlar tanlangan arizalarni to‘lagan. Ikkinchi xarajat bo‘lmaydi.',
 'Закрываем…': 'Yopilmoqda…',
 'Закрыть однозначные: {count}': 'Bir qiymatlilarni yopish: {count}',
 'Закрыть однозначные: {count}, выбранные вручную: {manual}': 'Bir qiymatlilarni yopish: {count}, qo‘lda tanlanganlar: {manual}',
 'Строки на проверке: сопоставьте вручную': 'Tekshiruvdagi satrlar: qo‘lda moslashtiring',
 'Ждут переноса операций: {count}': 'Operatsiyalar o‘tkazilishini kutmoqda: {count}',
 'Списание по этим заявкам учтено выпиской другого банка компании. Такая заявка закроется после «Перенести операции на другой банк»: операции старого банка переносятся на банк заявки, затем проверьте выписки заново.':
  'Bu arizalar bo‘yicha chiqim kompaniyaning boshqa banki ko‘chirmasida hisobga olingan. Bunday ariza «Operatsiyalarni boshqa bankka o‘tkazish»dan keyin yopiladi: eski bank operatsiyalari ariza bankiga o‘tkaziladi, so‘ng ko‘chirmalarni qayta tekshiring.',
 'Списание учтено выпиской старого банка «{from}». Перенесите операции на «{to}», затем проверьте заново.':
  'Chiqim eski bank «{from}» ko‘chirmasida hisobga olingan. Operatsiyalarni «{to}» bankiga o‘tkazing, keyin qayta tekshiring.',
 'Заявка на старом банке «{from}», а списание — в выписке «{to}». Смените банк оплаты заявки, затем проверьте заново.':
  'Ariza eski bank «{from}»da, chiqim esa «{to}» ko‘chirmasida. Arizaning to‘lov bankini almashtiring, keyin qayta tekshiring.',
 'Списание в выписке «{line}», а заявка на «{request}». Проверьте, каким банком оплачена заявка.':
  'Chiqim «{line}» ko‘chirmasida, ariza esa «{request}»da. Ariza qaysi bank orqali to‘langanini tekshiring.',
 'Открыть перенос операций': 'Operatsiyalarni o‘tkazishni ochish',
 // Списание учтено выпиской старого банка до даты переноса: перенос операций его не закроет.
 'Не закрываются переносом операций: {count}': 'Operatsiyalarni o‘tkazish bilan yopilmaydi: {count}',
 'Списание учтено выпиской старого банка до даты переноса — перенос операций его не закроет. Финансовый директор возвращает заявку на старый банк и сопоставляет её там.':
  'Chiqim eski bank ko‘chirmasida o‘tkazish sanasidan oldin hisobga olingan — operatsiyalarni o‘tkazish uni yopmaydi. Moliya direktori arizani eski bankka qaytaradi va uni o‘sha yerda moslashtiradi.',
 'Не закрываются автоматически: {count}': 'Avtomatik yopilmaydi: {count}',
 'Выписки не проверены: {count}': 'Tekshirilmagan ko‘chirmalar: {count}',
 'выбрано вручную': 'qo‘lda tanlangan',
 'Оплачено по строкам выписки: {count}.': 'Ko‘chirma satrlari bo‘yicha to‘langan: {count}.',
 'Ни одна строка не закрыта. Причины ниже.': 'Birorta satr yopilmadi. Sabablari quyida.',
 'Не удалось проверить выписки.': 'Ko‘chirmalarni tekshirib bo‘lmadi.',
 'Не удалось подтвердить закрытие.': 'Yopishni tasdiqlab bo‘lmadi.',
 'Ответ о закрытии не получен. Проверьте выписки заново перед повтором.':
  'Yopish haqida javob olinmadi. Takrorlashdan oldin ko‘chirmalarni qayta tekshiring.',
 'Строка сопоставлена с заявкой {number}.': 'Satr {number} arizasi bilan moslashtirildi.',
 'Не удалось подтвердить сопоставление.': 'Moslashtirishni tasdiqlab bo‘lmadi.',
 'Ответ о сопоставлении не получен. Проверьте выписки заново перед повтором.':
  'Moslashtirish haqida javob olinmadi. Takrorlashdan oldin ko‘chirmalarni qayta tekshiring.',
 'Ответ об отвязке не получен. Проверьте выписки заново перед повтором.':
  'Uzish haqida javob olinmadi. Takrorlashdan oldin ko‘chirmalarni qayta tekshiring.',
 // Server messages and journal actions (app/bank_statement_close_paid.py, app/bank_statement_reprocess_payments.py).
 'Закрыты оплаченные по выпискам': 'Ko‘chirmalar bo‘yicha to‘langan arizalar yopildi',
 'Закрыты заявки по строкам выписки': 'Arizalar ko‘chirma satrlari bo‘yicha yopildi',
 'На другом банке компании есть заявка с той же суммой и ИНН.': 'Kompaniyaning boshqa bankida xuddi shu summa va STIR bilan ariza bor.',
 'Списание распределено вручную как отдельный расход.': 'Chiqim qo‘lda alohida xarajat sifatida taqsimlangan.',
 'Выписка пока не сходится с учётом. Если раньше по этому счёту есть выписки с незакрытыми списаниями, закройте их и проверьте заново, иначе сопоставьте строку вручную.':
  'Ko‘chirma hozircha hisob bilan mos kelmaydi. Agar bu hisob bo‘yicha avvalroq yopilmagan chiqimli ko‘chirmalar bo‘lsa, ularni yoping va qayta tekshiring, aks holda satrni qo‘lda moslashtiring.',
 'Однозначной пары нет (другая дата без номера CF или несколько совпадений): сопоставьте строку вручную.':
  'Bir qiymatli juftlik yo‘q (CF raqamisiz boshqa sana yoki bir nechta moslik): satrni qo‘lda moslashtiring.',
 'Заявка или выписка изменились. Проверьте их заново.': 'Ariza yoki ko‘chirma o‘zgardi. Ularni qayta tekshiring.',
 'Счёт выписки в архиве.': 'Ko‘chirma hisobi arxivda.',
 'Счёт или валюта выписки изменились. Проверьте выписку.': 'Ko‘chirma hisobi yoki valyutasi o‘zgardi. Ko‘chirmani tekshiring.',
 'Итоги выписки не сходятся с банком: закройте её строки в самой выписке.':
  'Ko‘chirma yakunlari bank bilan mos kelmaydi: uning satrlarini ko‘chirmaning o‘zida yoping.',
 'Подтвердите закрытие оплаченных заявок.': 'To‘langan arizalarni yopishni tasdiqlang.',
 'Выберите строки для закрытия.': 'Yopish uchun satrlarni tanlang.',
 'Одна заявка выбрана для нескольких строк.': 'Bitta ariza bir nechta satr uchun tanlangan.',
 'Закрывает оплаченные заявки расчётный бухгалтер с доступом к заявкам и операциям.':
  'To‘langan arizalarni arizalar va operatsiyalarga kirish huquqi bor hisob-kitob buxgalteri yopadi.',
 'Выписки или заявки изменились. Проверьте заново.': 'Ko‘chirmalar yoki arizalar o‘zgardi. Qayta tekshiring.',
 'Выбранная строка недоступна для закрытия. Проверьте заново.': 'Tanlangan satrni yopib bo‘lmaydi. Qayta tekshiring.',
 'Ручной выбор доступен только для спорной строки. Проверьте заново.':
  'Qo‘lda tanlash faqat munozarali satr uchun mavjud. Qayta tekshiring.',
};
