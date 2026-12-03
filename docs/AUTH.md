# Авторизация: JWT + email magic link

## Модель

| Токен | Где живёт | TTL | Зачем |
|---|---|---|---|
| access JWT | httpOnly-cookie `access_token` (`path=/`) | 30 мин | запросы к API |
| refresh JWT | httpOnly-cookie `refresh_token` (`path=/api/v1/auth`) | 14 дней | получение новой пары |
| Bearer JWT | заголовок / localStorage | 30 мин | мобильное приложение (APK) |
| magic-ссылка | одноразовый токен в БД (только хэш) | 15 мин | вход без пароля |

- refresh-токены хранятся **хэшами SHA-256**, при обновлении старый отзывается (rotation).
- JS не может прочитать cookie — защита от XSS.
- magic-ссылка одноразова, TTL настраивается (`MAGIC_TTL_MIN`).
- Роли и права всегда перечитываются из БД, даже если в токене устарелая роль.

## База аккаунтов (своя, локальная, бесплатная)

Полноценная регистрация как у серьёзных сайтов — без внешних сервисов:

```
POST /api/v1/auth/register
{
  "username": "anna",
  "password": "strong-pass-123",     // минимум 8 символов
  "email": "anna@example.com",
  "first_name": "Анна",
  "last_name": "Иванова",
  "role": "guardian"                  // или patient
}
→ 201, {"id","username","role","email","demo_link"}
```

В базе `users` хранятся: username, email, хэш пароля (PBKDF2), имя/фамилия,
`display_name`, `email_verified`, `is_active`, `last_login_at`, `failed_logins`,
дата создания. Роли — в `memberships`, сессии — в `refresh_tokens`,
история действий — в `audit_log`. Всё в локальном SQLite, без оплаты.

- после регистрации приходит magic-ссылка для подтверждения email (`email_verified=1`);
- 5 неверных паролей → блокировка входа (429);
- `GET/PATCH /api/v1/account` — просмотр и правка своего профиля.

## Email magic link — основной вход

Пользователь вводит email → получает ссылку → по переходу получает JWT-cookie.
Ни пароля, ни SMS, ни Google Cloud. Как в нормальных сервисах (Notion, Medium).

```
POST /api/v1/auth/email/start
{"email":"you@gmail.com","role":"guardian"}
  → {"sent":true,"demo_link":"http://localhost:8000/api/v1/auth/email/callback?token=..."}

GET /api/v1/auth/email/callback?token=...
  → 307 на /guardian/ + httpOnly-cookie
  → GET /auth/me → {"role":"guardian", ...}
```

### Демо (включено сейчас)

`MAGIC_DEMO=true` — ссылка не отправляется, а возвращается в ответе API.
На сайте опекуна она появляется кликабельной под кнопкой. Можно проверить весь
сценарий без почты и SMTP.

### Бой

`MAGIC_DEMO=false` + бесплатный SMTP, например:

```
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USER=your@gmail.com
SMTP_PASSWORD=<app password>
MAGIC_FROM=your@gmail.com
FRONTEND_BASE_URL=https://example.com
```

Для Gmail нужен **App Password** (создаётся в аккаунте Google), но он не имеет
отношения к Google Cloud и работает бесплатно. Подойдёт любой SMTP-провайдер
с бесплатным лимитом (Resend, Mailtrap и т.п.).

## Пациента регистрирует опекун

Пациенту не нужно самому регистрироваться:

```
POST /api/v1/patients/invite
{"first_name":"Пётр","last_name":"Иванов","email":"patient@example.com"}
→ 201, {"patient_id","username","invite_url","expires_at"}
```

- опекун создаёт аккаунт пациента в локальной БД и сразу получает **одноразовую ссылку**;
- ссылка живёт `INVITE_TTL_DAYS=7` дней, токен хранится хэшем, после входа помечается использованной;
- переход `GET /api/v1/invite/{token}` ставит `email_verified=1`, выдаёт JWT-cookie и уводит на пациентское приложение `/`;
- для одиночного опекуна создаётся связь `GuardianPatient`, для корпоративного — ещё и `Membership(role=patient)` в его организации;
- ссылку опекун может просто скопировать и отправить пациенту (кнопка «Скопировать ссылку» на дашборде).

## Эндпоинты

| Метод | Путь | Назначение |
|---|---|---|
| POST | `/auth/register` | регистрация: email + пароль + имя → запись в базу |
| GET | `/account` | данные своего аккаунта |
| PATCH | `/account` | правка имени/фамилии/отображаемого имени |
| POST | `/patients/invite` | опекун создаёт пациента и получает ссылку |
| GET | `/invite/{token}` | пациент входит по ссылке от опекуна |
| POST | `/auth/signup` | создать аккаунт в локальной БД + magic-ссылка |
| POST | `/auth/email/start` | отправить magic-ссылку (вход/регистрация) |
| GET | `/auth/email/callback` | перейти по ссылке → JWT-cookie |
| POST | `/auth/register` | служебный аккаунт по паролю |
| POST | `/auth/login` | пароль → JWT + cookie |
| POST | `/auth/refresh` | ротация refresh → новая пара |
| POST | `/auth/logout` | отзыв refresh + очистка cookie |
| GET | `/auth/me` | актуальные роль, org_id, пациенты |
| GET | `/auth/google/start` | (опционально) Google OAuth |

## Роли после входа по ссылке

Новый пользователь получает роль из поля `role` запроса — `guardian` по умолчанию
или `patient`. Администратор организации может добавить его по email:

```
POST /organizations/{id}/members
{"username":"ivan@gmail.com","role":"staff"}
```

## Google OAuth (подключён и активен)

- Проект Google Cloud: `tablets-kz`.
- OAuth consent screen: External, режим **Testing**, scopes `openid/email/profile`,
  тестовый пользователь `alivenoviop@gmail.com` (верификация не нужна).
- OAuth client: Web application `tablets-web`, redirect
  `http://localhost:8000/api/v1/auth/google/callback`.
- Ключи лежат в `.env` (`GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`), `AUTH_MODE=google`.
- Кнопка «Войти через Google» показывается на сайте опекуна.
- Полный сценарий проверен в браузере: выбор аккаунта → согласие → редирект →
  JWT-cookie → дашборд `alivenoviop · опекун · одиночный режим`.

Для прода: HTTPS, `COOKIE_SECURE=true`, redirect URI на домене и (при желании)
публикация приложения в OAuth consent screen вместо Testing.

## Что осталось для прода

- HTTPS + `COOKIE_SECURE=true`.
- Свой SMTP с реальной доставкой и доменом отправителя.
- Случайные `JWT_SECRET` / `JWT_REFRESH_SECRET`, не в git.
- Позже для клиник КЗ — ЭЦП/NCALayer (eGov.kz) как отдельный провайдер.

## Тесты

`tests/test_auth.py` — 13 тестов: cookie, JWT, ротация/отзыв refresh, logout,
4 magic-link сценария, 2 саморегистрации, Google-демо, state. Всего **115 тестов**.
