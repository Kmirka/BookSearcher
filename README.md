# BookNest

## Що зроблено

- **Реєстрація / Вхід** (`/register`, `/login`) — пароль тепер зберігається як хеш (`werkzeug.security`), а не у відкритому вигляді, як було раніше.
- **Головне меню** (`/main`) — зліва сітка книг (по 4 в ряд), справа список жанрів, під верхньою панеллю — суцільна лінія на всю ширину, нижче при прокрутці — блок "Популярні автори".
- **Мої книги** (`/my-books`) — кнопка в правому верхньому куті головного меню веде сюди. Тут можна додати книгу (назва, автор, жанр, статус "хочу прочитати"/"прочитано") і видалити її зі списку.
- Виправлено баг з `app.run(debug=True)`, який виконувався навіть при імпорті файлу (тепер під `if __name__ == "__main__":`).

## Налаштування Supabase

У вас вже є таблиця `kick` (name, password). Потрібно додати ще одну таблицю для книг користувача:

```sql
create table user_books (
    id serial primary key,
    username text references kick(name) on delete cascade,
    title text not null,
    author text,
    genre text,
    cover_url text,
    status text default 'to_read',
    created_at timestamp default now()
);
```

Каталог книг, жанри і популярні автори на головній сторінці поки що — мокові дані прямо в `main.py` (списки `BOOKS`, `GENRES`, `POPULAR_AUTHORS`). Якщо захочете — це легко винести в окрему таблицю `books` у Supabase так само, як зроблено для `user_books`.

## Запуск

```bash
pip install -r requirements.txt
cp .env.example .env   # і вписати свої дані Supabase
python main.py
```

Відкрити `http://127.0.0.1:5000/` — перекине на сторінку входу/реєстрації.
