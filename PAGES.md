# Карта страниц «Арендометра»

Документ описывает все страницы приложения: текущие маршруты, права доступа,
названия шаблонов и запланированный интерфейс арендодателя вместо Django-админки.

Легенда статусов: **работает** — реализовано и покрыто тестами; **план** — согласовано,
но ещё не сделано.

## Главная страница

Главной страницы «вообще» нет — приложение делит вход по роли:

| Кто | Главная страница | URL | Имя маршрута | Статус |
|---|---|---|---|---|
| Арендатор | **«Личный кабинет»** | `/` | `portal:dashboard` | работает |
| Собственник (владелец контура) | **«Панель управления»** — дашборд собственника | `/manage/` | `manage:dashboard` | работает |
| Сотрудник собственника | **«Панель управления»** — доступные ему здания и разделы | `/manage/` | `manage:dashboard` | работает |
| Платформенный администратор | **«Админка»** — стартовая страница Django-админки | `/admin/` | `admin:index` | работает |

То есть «главная» для арендатора называется **«Личный кабинет»**, для собственника
и его сотрудников — **«Панель управления»** (`/manage/`). Django-админка
(`/admin/`) остаётся расширенным справочником платформенного администратора.

Логин общий: `/login/`. После входа Django ведёт на `LOGIN_REDIRECT_URL = portal:dashboard`;
арендодатель с этой страницы переадресуется в `/manage/`.

## Дерево маршрутов

### Сейчас

```
/manage/                       Панель управления (собственник)
├── /manage/readings/          Показания: массовый ввод за месяц
├── /manage/accruals/          Начисления
│   ├── /manage/accruals/new/  Новое начисление (вручную или расчётом)
│   └── /manage/accruals/<id>/ Карточка: строки, оплаты, документы
├── /manage/documents/<id>/    Закрывающий документ (HTML)
└── /manage/documents/<id>/send-email/  POST: отправить счёт на email

/                              Личный кабинет (арендатор)
├── /profile/                  Профиль: ФИО, телефон, email
├── /contracts/                Мои договоры
│   └── /contracts/<id>/       Договор: условия, планы, счётчики, начисления
├── /accruals/                 Начисления
│   └── /accruals/<id>/        Начисление: строки, оплаты, документы, «сообщить об оплате»
├── /readings/                 Показания счётчиков
│   └── /readings/new/         Передать показания
├── /documents/                Закрывающие документы
│   └── /documents/<id>/       Документ (HTML, печать/сохранение в PDF)
├── /payments/                 POST-приём сообщения об оплате (не отдельная страница)
├── /max/                      Персональная MAX-ссылка
├── /notifications/            Центр уведомлений арендатора
└── /team/                     Команда арендатора (только руководитель)
    ├── /team/new/
    ├── /team/<id>/edit/
    └── /team/<id>/delete/

/login/                        Вход
/logout/                       Выход (POST)
/admin/                        Панель арендодателя (Django-админка)
/admin/login/                  Вход в админку
/healthz/                      Проверка живости (JSON, для Docker healthcheck)
/media/<path>                  Планы и файлы документов (в Docker — SERVE_MEDIA=1)
/static/<path>                 CSS и статика (WhiteNoise)
```

### Интерфейс арендодателя: полная карта

Реализованы все разделы панели; Django-админка осталась расширенным
справочником для удаления записей и сброса паролей.

```
/manage/                       Панель управления (главная арендодателя)
├── /manage/landlords/         Реквизиты арендодателя
│   └── /manage/landlords/<id>/edit/
├── /manage/team/              Команда собственника: роли, права, здания
│   ├── /manage/team/new/
│   ├── /manage/team/<id>/edit/
│   └── /manage/team/<id>/delete/  POST
├── /manage/buildings/         Здания: список
│   ├── /manage/buildings/new/         Новое здание
│   ├── /manage/buildings/<id>/        Карточка: помещения, план, доля загрузки
│   ├── /manage/buildings/<id>/edit/   Редактирование
│   └── /manage/buildings/<id>/passport/  Паспорт объекта: участки и документы
│       ├── /land-plots/new/                 Новый земельный участок
│       ├── /land-plots/<id>/edit/           Редактирование участка
│       ├── /land-plots/<id>/delete/         POST: удалить участок
│       ├── /documents/new/                  Новый документ объекта
│       ├── /documents/<id>/edit/            Редактирование документа
│       └── /documents/<id>/delete/          POST: удалить документ
├── /manage/premises/          Помещения: список и создание
│   ├── /manage/premises/new/          Новое помещение
│   └── /manage/premises/<id>/edit/    Редактирование (площадь, план)
├── /manage/tenants/           Арендаторы
│   ├── /manage/tenants/new/           Новый арендатор
│   ├── /manage/tenants/<id>/          Карточка + «создать учётную запись»
│   └── /manage/tenants/<id>/edit/     Редактирование
├── /manage/dadata/inn/        GET JSON: реквизиты по ИНН (DaData) для форм
├── /manage/dadata/address/    GET JSON: подсказки адреса (DaData)
├── /manage/dadata/party/      GET JSON: поиск организаций по названию
├── /manage/dadata/bank/       GET JSON: банк по БИК (DaData)
├── /manage/contracts/         Договоры
│   ├── /manage/contracts/new/         Новый договор (живой расчёт доли и аренды)
│   ├── /manage/contracts/<id>/        Карточка договора
│   └── /manage/contracts/<id>/edit/   Редактирование
├── /manage/equipment/         Оборудование
│   ├── /manage/equipment/new/
│   ├── /manage/equipment/<id>/edit/
│   └── /manage/equipment/<id>/archive/  POST: мягкая архивация
├── /manage/services/          Услуги и тарифы здания
│   ├── /manage/services/new/          Новая услуга
│   ├── /manage/services/<id>/edit/    Редактирование
│   └── /manage/services/<id>/tariffs/ Тарифы по месяцам (по счётчику)
├── /manage/meters/            Счётчики (индивидуальные и общедомовые)
│   ├── /manage/meters/new/            Новый счётчик
│   └── /manage/meters/<id>/edit/      Редактирование
├── /manage/building-meters/new/       Новый общедомовой счётчик
├── /manage/building-meters/<id>/edit/ Редактирование общедомового счётчика
├── /manage/readings/          Показания: массовый ввод за месяц
├── /manage/building-charges/  Ручные суммы по услугам «По площади»
├── /manage/accruals/          Начисления по периодам
│   ├── /manage/accruals/generate/     Сформировать за месяц
│   ├── /manage/accruals/<id>/         Карточка начисления
│   └── /manage/accruals/<id>/issue/   POST: выставить + документы
├── /manage/payments/          Оплаты
│   └── /manage/payments/new/          Внести оплату
├── /manage/receivables/       Реестр дебиторки: сроки, просрочка, возраст долга
│   └── /manage/receivables/export.csv  Экспорт CSV с текущими фильтрами
├── /manage/payables/          Кредиторка: счета поставщиков и оплаты
│   ├── /manage/payables/new/
│   ├── /manage/payables/<id>/
│   ├── /manage/payables/<id>/edit/
│   ├── /manage/payables/<id>/payments/   POST: внести оплату
│   └── /manage/payables/<id>/delete/     POST
├── /manage/suppliers/         Поставщики
│   ├── /manage/suppliers/new/
│   └── /manage/suppliers/<id>/edit/
├── /manage/taxes/             Ручные налоговые начисления
│   ├── /manage/taxes/new/
│   ├── /manage/taxes/<id>/edit/
│   └── /manage/taxes/<id>/pay/           POST: отметить оплаченным
├── /manage/reports/           Отчёты и CSV-выгрузки
│   ├── /manage/reports/accruals.csv
│   ├── /manage/reports/payments.csv
│   ├── /manage/reports/payables.csv
│   └── /manage/reports/taxes.csv
└── /manage/documents/         Закрывающие документы (список, открыть)
```

## Текущие страницы арендатора

| № | Название | URL | Имя маршрута | Шаблон | Доступ | Статус |
|---|---|---|---|---|---|---|
| 1 | Личный кабинет | `/` | `portal:dashboard` | `portal/dashboard.html` | арендатор | работает |
| 2 | Мои договоры | `/contracts/` | `portal:contracts` | `portal/contracts.html` | арендатор | работает |
| 3 | Договор | `/contracts/<id>/` | `portal:contract_detail` | `portal/contract_detail.html` | арендатор, только свой | работает |
| 4 | Начисления | `/accruals/` | `portal:accruals` | `portal/accruals.html` | арендатор | работает |
| 5 | Начисление | `/accruals/<id>/` | `portal:accrual_detail` | `portal/accrual_detail.html` | арендатор, только своё | работает |
| 6 | Показания счётчиков | `/readings/` | `portal:readings` | `portal/readings.html` | арендатор | работает |
| 7 | Передать показания | `/readings/new/` | `portal:reading_create` | `portal/reading_form.html` | арендатор | работает |
| 8 | Закрывающие документы | `/documents/` | `portal:documents` | `portal/documents.html` | арендатор | работает |
| 9 | Документ (просмотр) | `/documents/<id>/` | `portal:document_view` | `documents/upd.html`, `documents/invoice.html` | арендатор, только свой | работает |
| 10 | Команда | `/team/` | `portal:team` | `portal/team.html` | руководитель арендатора | работает |
| 11 | Новый сотрудник | `/team/new/` | `portal:team_create` | `portal/team_form.html` | руководитель арендатора | работает |
| 12 | Изменение сотрудника | `/team/<id>/edit/` | `portal:team_edit` | `portal/team_form.html` | руководитель арендатора | работает |
| 13 | Удаление сотрудника | `/team/<id>/delete/` | `portal:team_delete` | — | руководитель арендатора, POST | работает |
| 14 | Уведомления | `/notifications/` | `portal:notifications` | `portal/notifications.html` | пользователь арендатора | работает |

Правило изоляции: пользователь кабинета определяется по `TenantMembership`
(для старых данных — по `Tenant.user`); все выборки фильтруются по его
арендатору, чужой договор/начисление/документ отдаёт 404.

Роли: **руководитель** — полный доступ и `/team/`; **бухгалтер** — просмотр и
сообщения об оплатах; **сотрудник** — просмотр и передача показаний.
Создание и изменение сотрудников, удаление и роли — только у руководителя.
У каждого пользователя личная MAX-ссылка. Уведомления (`/notifications/`)
создаются при выставлении начислений/документов, а также планировщиком —
напоминания о показаниях и просроченной оплате; письма уходят при настроенном
SMTP.

На главной странице кабинета видны «Начислено всего», «Оплачено» и
«Задолженность»; в карточке договора — день начисления, дата ближайшего
начисления и привязанное оборудование. Долг появляется автоматически: сервис
`scheduler` раз в минуту проверяет день начисления из договора и создаёт
начисление за текущий месяц. Аренда оборудования выводится отдельной колонкой
в начислениях и отдельной строкой в карточке начисления и документах.

## Текущие служебные и общие страницы

| № | Название | URL | Имя маршрута | Доступ | Статус |
|---|---|---|---|---|---|
| 10 | Вход | `/login/` | `login` | аноним | работает |
| 11 | Выход | `/logout/` | `logout` | авторизованный (POST) | работает |
| 12 | Проверка живости | `/healthz/` | `healthz` | сервис | работает |
| 13 | Файлы планов/документов | `/media/<path>` | — | по ссылке из кабинета | работает |
| 14 | Сообщить об оплате | `/payments/` | `portal:payment_create` | арендатор (POST) | работает |

## Текущая Django-админка

Django-админка остаётся расширенным справочником. Разделы:

| Раздел | URL | Модели |
|---|---|---|
| Главная админки | `/admin/` | сводка |
| Арендодатели | `/admin/buildings/landlord/` | `Landlord` |
| Здания | `/admin/buildings/building/` | `Building` + помещения inline |
| Помещения | `/admin/buildings/premises/` | `Premises` |
| Арендаторы | `/admin/contracts/tenant/` | `Tenant`, действие «Создать учётную запись» |
| Договоры | `/admin/contracts/contract/` | `Contract`, inline «Оборудование в договоре», действие «Начислить за прошлый месяц» |
| Оборудование | `/admin/equipment/equipment/` | `Equipment` |
| Оборудование в договорах | `/admin/equipment/contractequipment/` | `ContractEquipment` |
| Услуги | `/admin/metering/utilityservice/` | `UtilityService` |
| Счётчики | `/admin/metering/meter/` | `Meter` |
| Показания счётчиков | `/admin/metering/meterreading/` | `MeterReading` |
| Общедомовые счётчики | `/admin/metering/buildingmeter/` | `BuildingMeter` |
| Показания общедомовых | `/admin/metering/buildingmeterreading/` | `BuildingMeterReading` |
| Начисления по зданию | `/admin/metering/servicecharge/` | `ServiceCharge` |
| Начисления | `/admin/billing/accrual/` | `Accrual`, действия «Пересчитать», «Выставить и сформировать документы» |
| Оплаты | `/admin/billing/payment/` | `Payment` |
| Документы | `/admin/documents/closingdocument/` | `ClosingDocument` |
| Пользователи | `/admin/accounts/user/` | `User` (роль, телефон) |
| Сотрудники собственника | `/admin/accounts/ownermembership/` | `OwnerMembership` (роль, права, здания) |

## Страницы собственника (реализованы)

| № | Название | URL | Имя маршрута | Назначение |
|---|---|---|---|---|
| 15 | Панель управления | `/manage/` | `manage:dashboard` | **работает:** загрузка площадей, начисления за месяц, долги, последние показания |
| 16 | Здания | `/manage/buildings/` | `manage:buildings` | список зданий и загрузки |
| 17 | Новое здание | `/manage/buildings/new/` | `manage:building_create` | адрес, общая площадь, план |
| 18 | Карточка здания | `/manage/buildings/<id>/` | `manage:building_detail` | помещения, услуги, счётчики, договоры |
| 19 | Редактирование здания | `/manage/buildings/<id>/edit/` | `manage:building_edit` | — |
| 20 | Помещения | `/manage/premises/` | `manage:premises` | список помещений и долей |
| 21 | Новое помещение | `/manage/premises/new/` | `manage:premise_create` | номер, этаж, площадь, план |
| 22 | Редактирование помещения | `/manage/premises/<id>/edit/` | `manage:premise_edit` | — |
| 23 | Арендаторы | `/manage/tenants/` | `manage:tenants` | список, тип (физлицо/ИП/ООО) |
| 24 | Новый арендатор | `/manage/tenants/new/` | `manage:tenant_create` | реквизиты |
| 25 | Карточка арендатора | `/manage/tenants/<id>/` | `manage:tenant_detail` | договоры, доступ в кабинет, «создать учётную запись» |
| 26 | Редактирование арендатора | `/manage/tenants/<id>/edit/` | `manage:tenant_edit` | — |
| 27 | Договоры | `/manage/contracts/` | `manage:contracts` | список, фильтры по зданию/статусу |
| 28 | Новый договор | `/manage/contracts/new/` | `manage:contract_create` | площадь, ставка, живой расчёт доли |
| 29 | Карточка договора | `/manage/contracts/<id>/` | `manage:contract_detail` | условия, начисления, документы |
| 30 | Редактирование договора | `/manage/contracts/<id>/edit/` | `manage:contract_edit` | — |
| 31 | Услуги | `/manage/services/` | `manage:services` | тарифы, способ распределения |
| 32 | Новая услуга | `/manage/services/new/` | `manage:service_create` | по счётчику / по доле |
| 33 | Редактирование услуги | `/manage/services/<id>/edit/` | `manage:service_edit` | — |
| 34 | Счётчики | `/manage/meters/` | `manage:meters` | индивидуальные и общедомовые |
| 35 | Новый счётчик | `/manage/meters/new/` | `manage:meter_create` | — |
| 36 | Редактирование счётчика | `/manage/meters/<id>/edit/` | `manage:meter_edit` | — |
| 37 | Массовый ввод показаний | `/manage/readings/` | `manage:readings` | **работает:** индивидуальные и общедомовые счётчики, фильтр по услуге |
| 38 | Начисления | `/manage/accruals/` | `manage:accruals` | **работает:** по периодам, суммы, долги |
| 39 | Создание начисления | `/manage/accruals/new/` | `manage:accrual_create` | **работает:** вручную (только аренда) или полный расчёт по показаниям |
| 40 | Карточка начисления | `/manage/accruals/<id>/` | `manage:accrual_detail` | **работает:** строки, оплаты, документы, действия |
| 41 | Выставить начисление | `/manage/accruals/<id>/issue/` | `manage:accrual_issue` | **работает:** POST: статус + УПД/счёт |
| 42 | Оплаты | `/manage/payments/` | `manage:payments` | реестр оплат и задолженностей |
| 43 | Новая оплата | `/manage/payments/new/` | `manage:payment_new` | договор, сумма, дата |
| 44 | Документы | `/manage/documents/` | `manage:documents` | УПД и счета, открыть/скачать |
| 45 | Реквизиты собственника | `/manage/landlords/` | `manage:landlords` | свой профиль, редактирование |
| 46 | Оборудование | `/manage/equipment/` | `manage:equipment` | список, создание, редактирование |
| 47 | Начисления по зданию | `/manage/building-charges/` | `manage:building_charges` | ручные суммы для услуг по доле |
| 48 | Общедомовые счётчики | `/manage/building-meters/new/` | `manage:building_meter_create` | создание и редактирование |
| 49 | Команда | `/manage/team/` | `manage:team` | сотрудники, роли, права, доступные здания |
| 50 | Новый сотрудник | `/manage/team/new/` | `manage:team_create` | создание учётной записи и выдача логина/пароля |
| 51 | Изменение сотрудника | `/manage/team/<id>/edit/` | `manage:team_edit` | роль, права, здания |
| 52 | Удаление из команды | `/manage/team/<id>/delete/` | `manage:team_delete` | POST; только владелец контура |
| 53 | Паспорт объекта | `/manage/buildings/<id>/passport/` | `manage:building_passport` | ФИАС, кадастр, площадь сдачи, участки, документы |
| 54 | Новый земельный участок | `/manage/buildings/<id>/land-plots/new/` | `manage:land_plot_create` | площадь, кадастровый номер |
| 55 | Изменение участка | `/manage/buildings/<id>/land-plots/<id>/edit/` | `manage:land_plot_edit` | — |
| 56 | Удаление участка | `/manage/buildings/<id>/land-plots/<id>/delete/` | `manage:land_plot_delete` | POST |
| 57 | Новый документ объекта | `/manage/buildings/<id>/documents/new/` | `manage:building_document_create` | тип, номер, даты, файл |
| 58 | Изменение документа | `/manage/buildings/<id>/documents/<id>/edit/` | `manage:building_document_edit` | — |
| 59 | Удаление документа | `/manage/buildings/<id>/documents/<id>/delete/` | `manage:building_document_delete` | POST |
| 60 | Дебиторка | `/manage/receivables/` | `manage:receivables` | реестр долгов на дату, возраст, фильтры |
| 61 | Экспорт дебиторки | `/manage/receivables/export.csv` | `manage:receivables_export` | CSV с учётом фильтров |
| 62 | Кредиторка | `/manage/payables/` | `manage:payables` | счета поставщиков, долг и просрочка |
| 63 | Новый счёт поставщика | `/manage/payables/new/` | `manage:payable_create` | поставщик, здание, сумма, срок, файл |
| 64 | Карточка счёта | `/manage/payables/<id>/` | `manage:payable_detail` | реквизиты и оплаты поставщику |
| 65 | Изменение счёта | `/manage/payables/<id>/edit/` | `manage:payable_edit` | — |
| 66 | Оплата счёта | `/manage/payables/<id>/payments/` | `manage:payable_payment_create` | POST: частичная оплата |
| 67 | Поставщики | `/manage/suppliers/` | `manage:suppliers` | список и счета поставщиков |
| 68 | Новый поставщик | `/manage/suppliers/new/` | `manage:supplier_create` | — |
| 69 | Изменение поставщика | `/manage/suppliers/<id>/edit/` | `manage:supplier_edit` | — |
| 70 | Налоги | `/manage/taxes/` | `manage:taxes` | ручные начисления и сроки |
| 71 | Новый налог | `/manage/taxes/new/` | `manage:tax_create` | вид, объект, период, сумма |
| 72 | Изменение налога | `/manage/taxes/<id>/edit/` | `manage:tax_edit` | — |
| 73 | Отметить налог оплаченным | `/manage/taxes/<id>/pay/` | `manage:tax_pay` | POST |
| 74 | Отчёты и выгрузки | `/manage/reports/` | `manage:reports` | сводка и CSV-ссылки |
| 75 | CSV начислений | `/manage/reports/accruals.csv` | `manage:report_accruals_csv` | за период и по зданию |
| 76 | CSV оплат | `/manage/reports/payments.csv` | `manage:report_payments_csv` | за период и по зданию |
| 77 | CSV кредиторки | `/manage/reports/payables.csv` | `manage:report_payables_csv` | по зданию |
| 78 | CSV налогов | `/manage/reports/taxes.csv` | `manage:report_taxes_csv` | по зданию |
| 79 | Поиск по ИНН | `/manage/dadata/inn/` | `manage:inn_lookup` | GET JSON для кнопки «Заполнить по ИНН» в формах арендатора и собственника |
| 80 | Тарифы по месяцам | `/manage/services/<id>/tariffs/` | `manage:service_tariffs` | месячные тарифы услуги «По счётчику» |
| 81 | Архив оборудования | `/manage/equipment/<id>/archive/` | `manage:equipment_archive` | POST: скрыть свободное оборудование; вернуть через админку |
| 82 | Подсказки адреса | `/manage/dadata/address/?q=…` | `manage:address_suggest` | GET JSON для асинхронного выбора адреса |
| 83 | Поиск организации | `/manage/dadata/party/?q=…` | `manage:party_suggest` | GET JSON: поиск по названию, затем заполнение по ИНН |
| 84 | Банк по БИК | `/manage/dadata/bank/?bik=…` | `manage:bank_lookup` | GET JSON: банк, корр. счёт, статус |
| 85 | Отправить счёт на email | `/manage/documents/<id>/send-email/` | `manage:document_send_email` | POST: повторная отправка счёта; статус в `emailed_at` |
| 86 | Отправить счёт в MAX | `/manage/documents/<id>/send-max/` | `manage:document_send_max` | POST: отправка счёта пользователям с привязанным MAX; статус в `max_sent_at` |
| 87 | Подтвердить заявку на оплату | `/manage/payment-requests/<id>/confirm/` | `manage:payment_request_confirm` | POST: создать оплату датой внесения |
| 88 | Отклонить заявку на оплату | `/manage/payment-requests/<id>/reject/` | `manage:payment_request_reject` | POST: отклонить заявку без оплаты |

## Права доступа

| Роль | Что доступно | Куда ведёт вход |
|---|---|---|
| Аноним | `/login/`, `/healthz/`, `/media/` по прямой ссылке | `/login/` |
| Арендатор | `/`, `/contracts/…`, `/accruals/…`, `/readings/…`, `/documents/…`, `/payments/` (POST) | `/` |
| Собственник контура (`OwnerMembership.role=owner`) | `/manage/` — все здания контура, все права, `/manage/team/`; `/admin/` только если `is_staff` | `/manage/` |
| Сотрудник собственника (manager, accountant, viewer) | `/manage/` — только назначенные здания; запись — по выданным правам; без `/manage/team/` | `/manage/` |
| Платформенный администратор | `/admin/` — вся админка и справочники (включая `OwnerMembership`); `/manage/` — только при наличии membership | `/admin/` |
| Сервис | `/healthz/`, `/media/`, `/static/` | — |

Доступ к `/manage/` — только при наличии `OwnerMembership`. Арендатор,
зашедший на `/manage/`, получает редирект в свой кабинет; пользователь без
membership — 403. Роль `User.role=landlord` без membership доступа к панели
не даёт. Суперпользователь без membership видит админку, но не панель.

Права на действия: `properties` (здания и помещения), `metering` (услуги,
счётчики, показания, ручные суммы), `equipment`, `tenants`, `contracts`,
`finance` (начисления и оплаты), `organization` (реквизиты). У владельца
контура все права; у manager по умолчанию все кроме `organization`, у accountant —
`metering` и `finance`, у viewer прав на запись нет. Управление командой —
только у владельца контура. Чужой контур и чужие здания отдают 404.
Финансовые реестры (дебиторка, кредиторка, налоги) читаются сотрудниками
в пределах доступных зданий; создание, изменение и оплата требуют права
`finance`.

## Соглашения по именам

* Пространство имён кабинета: `portal:` — `reverse("portal:accrual_detail", args=[pk])`.
* Пространство имён нового интерфейса арендодателя: `manage:`.
* Шаблоны кабинета: `templates/portal/*.html`; интерфейса арендодателя — `templates/manage/*.html`.
* Базовые шаблоны: `templates/base.html` (кабинет), `templates/manage/base.html` (панель
  с сайдбаром).
* URL-имена: список — существительное во множественном (`contracts`), карточка —
  `contract_detail`, форма — `contract_create` / `contract_edit`, действие — глагол
  (`accrual_issue`).

## Что считается «главной» в навигации

* Кабинет арендатора: логотип и пункт «Личный кабинет» ведут на `/`.
* Панель арендодателя: логотип и пункт «Панель управления» ведут на `/manage/`.
* Хлебные крошки на внутренних страницах: `Панель управления / Здания / БЦ «Меридиан»`.
