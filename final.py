from flask import Flask, render_template, request, redirect, session, url_for, jsonify
from werkzeug.security import generate_password_hash, check_password_hash
from supabase import create_client, Client
from dotenv import load_dotenv
import os
import requests
import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("booknest")

load_dotenv()  # для завантаження .env

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", "dev-secret-change-me")  # обов'язково змінити у .env для продакшену

SUPABASE_URL = os.getenv("LINK_DB")
SUPABASE_KEY = os.getenv("API_KEY")

# Ключ Google Books API. Технічно пошук працює і без нього, але анонімні
# запити мають низький спільний ліміт (легко впираєтесь у нього при більшій
# кількості книг/користувачів). З безкоштовним ключем ліміт — 10 000
# запитів на день. Реєстрація безкоштовна, картка не потрібна:
# https://console.cloud.google.com/apis/library/books.googleapis.com
GOOGLE_BOOKS_API_KEY = os.getenv("GOOGLE_BOOKS_API_KEY", "")
if not GOOGLE_BOOKS_API_KEY:
    logger.warning(
        "GOOGLE_BOOKS_API_KEY не встановлено — пошук книг працюватиме, "
        "але з набагато нижчим денним лімітом запитів. "
        "Отримати безкоштовний ключ: "
        "https://console.cloud.google.com/apis/library/books.googleapis.com"
    )

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)


# ==================== Користувачі (таблиця "kick") ====================

def get_user(username):
    result = supabase.table("kick").select("*").eq("name", username).execute()
    return result.data[0] if result.data else None


def create_user(username, password):
    # Пароль ЗАВЖДИ зберігаємо як хеш, а не у відкритому вигляді
    password_hash = generate_password_hash(password)
    supabase.table("kick").insert({
        "name": username,
        "password": password_hash
    }).execute()


# ==================== "Мої книги" (таблиця "user_books") ====================
#
# Цю таблицю треба створити в Supabase (SQL editor):
#
# create table user_books (
#     id serial primary key,
#     username text not null,  -- без foreign key на kick(name)
#     title text not null,
#     author text,
#     genre text,
#     cover_url text,
#     description text,
#     published_year text,
#     status text default 'to_read',  -- 'to_read' | 'read'
#     created_at timestamp default now()
# );

def get_user_books(username):
    result = supabase.table("user_books").select("*").eq("username", username).order("created_at", desc=True).execute()
    return result.data


def fetch_book_info(title, author=""):
    """
    Шукає інформацію про книгу (жанр, обкладинку, опис, рік видання).
    Google Books — основне джерело (найбільша база, найкраща якість опису
    та жанру). Open Library підключається лише якщо Google Books взагалі
    нічого не знайшов — просто щоб не лишати книгу зовсім без даних.
    """
    info = {
        "genre": "",
        "author": author,
        "cover_url": "",
        "description": "",
        "published_year": "",
    }

    found = _fill_from_google_books(title, author, info)

    if not found:
        _fill_from_open_library(title, author, info)

    return info


def _google_books_request(query):
    params = {"q": query, "maxResults": 10}
    if GOOGLE_BOOKS_API_KEY:
        params["key"] = GOOGLE_BOOKS_API_KEY

    response = requests.get(
        "https://www.googleapis.com/books/v1/volumes",
        params=params,
        timeout=5,
        headers={"User-Agent": "BookNest/1.0"},
    )
    logger.info("Google Books: %r -> HTTP %s", query, response.status_code)
    response.raise_for_status()
    return response.json().get("items", [])


def _fill_from_google_books(title, author, info):
    """
    Пробує кілька варіантів запиту від найточнішого до найширшого, бо
    жорсткі intitle:/inauthor: часто дають 0 результатів при неточному
    написанні, а вільний запит іноді підтягує геть не ту книгу.
    Повертає True, якщо щось знайдено і записано в info.
    """
    queries = []
    if author:
        queries.append(f'intitle:"{title}" inauthor:"{author}"')
    queries.append(f"{title} {author}".strip())
    if title not in queries:
        queries.append(title)

    items = []
    for query in queries:
        try:
            items = _google_books_request(query)
        except requests.RequestException as exc:
            logger.warning("Google Books request failed for %r: %s", query, exc)
            continue
        if items:
            break

    if not items:
        logger.info("Google Books: no results for %r / %r after all query variants", title, author)
        return False

    # Беремо перший результат для тексту (жанр/опис/рік),
    # але для обкладинки перебираємо всі результати —
    # не в кожного видання Google Books зберігає imageLinks.
    volume = items[0].get("volumeInfo", {})

    if not author and volume.get("authors"):
        info["author"] = ", ".join(volume["authors"])
    if volume.get("categories"):
        info["genre"] = ", ".join(volume["categories"])
    if volume.get("description"):
        info["description"] = volume["description"][:500]
    if volume.get("publishedDate"):
        info["published_year"] = volume["publishedDate"][:4]

    for item in items:
        image_links = item.get("volumeInfo", {}).get("imageLinks", {})
        cover = (
            image_links.get("thumbnail")
            or image_links.get("smallThumbnail")
            or image_links.get("large")
            or image_links.get("medium")
        )
        if cover:
            info["cover_url"] = cover.replace("http://", "https://")
            break

    return True


def _fill_from_open_library(title, author, info):
    try:
        response = requests.get(
            "https://openlibrary.org/search.json",
            params={"title": title, "author": author, "limit": 5},
            timeout=5,
            headers={"User-Agent": "BookNest/1.0"},
        )
        logger.info("Open Library: %s / %s -> HTTP %s", title, author, response.status_code)
        response.raise_for_status()
        docs = response.json().get("docs", [])
    except requests.RequestException as exc:
        logger.warning("Open Library request failed for %r/%r: %s", title, author, exc)
        return

    for doc in docs:
        cover_id = doc.get("cover_i")
        if not cover_id:
            continue

        info["cover_url"] = f"https://covers.openlibrary.org/b/id/{cover_id}-L.jpg"

        if not info["genre"] and doc.get("subject"):
            info["genre"] = ", ".join(doc["subject"][:3])
        if not info["author"] and doc.get("author_name"):
            info["author"] = ", ".join(doc["author_name"])
        if not info["published_year"] and doc.get("first_publish_year"):
            info["published_year"] = str(doc["first_publish_year"])
        break


def add_user_book(username, title, author, genre, status, cover_url="", description="", published_year=""):
    supabase.table("user_books").insert({
        "username": username,
        "title": title,
        "author": author,
        "genre": genre,
        "status": status,
        "cover_url": cover_url,
        "description": description,
        "published_year": published_year,
    }).execute()


def delete_user_book(username, book_id):
    supabase.table("user_books").delete().eq("id", book_id).eq("username", username).execute()


# ==================== Каталог книг / жанри / автори (поки моки) ====================
# У майбутньому це теж варто винести в окрему таблицю "books" в Supabase.

GENRES = [
    "Фентезі", "Детектив", "Роман", "Трилер",
]

BOOKS = [
    {"title": "Посібник з убивства для хорошої дівчинки", "author": "Голлі Джексон", "genre": "Детектив", "cover": "https://booktop.com.ua/wp-content/uploads/2024/07/posibnik-z-ubivstva-dlya-horoshoyi-divchinki-300x439.jpg"},
    {"title": "Божественні супротивники",        "author": "Ребекка Росс", "genre": "Фентезі", "cover": "https://book-ye.com.ua/media/catalog/product/cache/79524a38d3bc3d0f3b6015a08841400c/3/8/388846a5-8421-11f0-81c0-005056b0789c_94e7b78e-8422-11f0-81c0-005056b0789c.jpg"},
    {"title": "Темний спадок",          "author": "Марина Ніцель",       "genre": "Фентезі", "cover": "https://book-ye.com.ua/media/catalog/product/cache/79524a38d3bc3d0f3b6015a08841400c/7/6/76ecddfe-cb9d-11f0-81c6-005056b0789c_edc0606d-cb9f-11f0-81c6-005056b0789c.jpg"},
    {"title": "Служниця",          "author": "Фріди Мак-Фадден",       "genre": "Трилер", "cover": "https://tse2.mm.bing.net/th/id/OIP.NVvmds78oPgakfhHwmR_ZwAAAA?r=0&w=237&h=391&rs=1&pid=ImgDetMain&o=7&rm=3"},
    {"title": "Розбите дзеркало", "author": "Агата Крісті", "genre": "Детектив", "cover": "https://sluhay.com/uploads/posts/books/2540/kristi-agata-trisnulo-dzerkalo.jpg"},
    {"title": "Гіпотеза кохання", "author": "Алі Гейзелвуд",       "genre": "Роман", "cover": "https://tse4.mm.bing.net/th/id/OIP.2rG8hF8g3h--CtOdSKcXzgAAAA?r=0&rs=1&pid=ImgDetMain&o=7&rm=3"},
    {"title": "Сем на зв'язку", "author": "Дастін Тао",       "genre": "Роман", "cover": "https://s1.vcdn.biz/static/f/11655366621/3096828036d94b0691a114897e590137.jpeg"},
    {"title": "Кожне моє слово", "author": "Тамара Айден Стоун", "genre": "Роман", "cover": "https://knizhki.com.ua/wp-content/uploads/2025/11/Kozhne-moye-slovo.jpg"},
]

POPULAR_AUTHORS = [
    {"name": "Ліна Костенко", "photo": "https://covers.openlibrary.org/a/id/6257850-M.jpg"},
    {"name": "Сергій Жадан", "photo": "https://covers.openlibrary.org/a/id/6221630-M.jpg"},
    {"name": "Джордж Орвелл", "photo": "https://covers.openlibrary.org/a/id/6041044-M.jpg"},
    {"name": "Френк Герберт", "photo": "https://covers.openlibrary.org/a/id/6041050-M.jpg"},
]


# ==================== Маршрути ====================

@app.route("/")
def index():
    if "username" in session:
        return redirect(url_for("main_menu"))
    return redirect(url_for("login"))


@app.route("/register", methods=["GET", "POST"])
def register():
    error = None
    if request.method == "POST":
        username = request.form["username"].strip()
        password = request.form["password"]
        if not username or not password:
            error = "Заповніть усі поля"
        elif get_user(username):
            error = "Користувач з таким іменем вже існує"
        else:
            create_user(username, password)
            session["username"] = username
            return redirect(url_for("main_menu"))
    return render_template("register.html", error=error)


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        username = request.form["username"].strip()
        password = request.form["password"]
        user = get_user(username)
        if user and check_password_hash(user["password"], password):
            session["username"] = username
            return redirect(url_for("main_menu"))
        error = "Невірний логін або пароль"
    return render_template("login.html", error=error)


@app.route("/logout")
def logout():
    session.pop("username", None)
    return redirect(url_for("login"))


@app.route("/main")
def main_menu():
    if "username" not in session:
        return redirect(url_for("login"))
    return render_template(
        "main.html",
        username=session["username"],
        genres=GENRES,
        books=BOOKS,
        authors=POPULAR_AUTHORS,
    )


@app.route("/api/preview-book")
def preview_book():
    """
    Використовується формою "Мої книги" для живого попереднього перегляду:
    поки користувач вводить назву/автора, фронтенд робить запит сюди
    і показує обкладинку, жанр, опис та рік видання ще ДО додавання книги.
    """
    if "username" not in session:
        return jsonify({"error": "unauthorized"}), 401

    title = request.args.get("title", "").strip()
    author = request.args.get("author", "").strip()

    if len(title) < 2:
        return jsonify({"error": "title too short"}), 400

    info = fetch_book_info(title, author)
    logger.info("Preview result for %r/%r: %s", title, author, info)
    return jsonify(info)


@app.route("/my-books", methods=["GET", "POST"])
def my_books():
    if "username" not in session:
        return redirect(url_for("login"))

    username = session["username"]

    if request.method == "POST":
        title = request.form["title"].strip()
        author = request.form.get("author", "").strip()
        status = request.form.get("status", "to_read")

        # Дані, які фронтенд уже підтягнув і показав у живому превʼю
        # (заповнюються JS-ом у прихованих полях після виклику /api/preview-book)
        genre = request.form.get("genre", "").strip()
        cover_url = request.form.get("cover_url", "").strip()
        description = request.form.get("description", "").strip()
        published_year = request.form.get("published_year", "").strip()

        # Якщо превʼю з якоїсь причини не спрацювало (JS вимкнено, користувач
        # надіслав форму дуже швидко тощо) — підтягуємо інформацію самі
        if not any([genre, cover_url, description, published_year]):
            info = fetch_book_info(title, author)
            genre = info["genre"]
            cover_url = info["cover_url"]
            description = info["description"]
            published_year = info["published_year"]
            if not author:
                author = info["author"]

        add_user_book(
            username,
            title=title,
            author=author,
            genre=genre,
            status=status,
            cover_url=cover_url,
            description=description,
            published_year=published_year,
        )
        return redirect(url_for("my_books"))

    books = get_user_books(username)
    return render_template("my_books.html", username=username, books=books)


@app.route("/my-books/delete/<int:book_id>", methods=["POST"])
def delete_my_book(book_id):
    if "username" not in session:
        return redirect(url_for("login"))
    delete_user_book(session["username"], book_id)
    return redirect(url_for("my_books"))


if __name__ == "__main__":
    app.run(debug=True)