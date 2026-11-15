"""
frontend — веб-интерфейс (Этап 2).

Сам не ходит в БД/кэш/брокер. Общается только с back-сервисами
(auth-service, posts-service) по HTTP внутри сети app_net.
Это важно для сегментации сетей (Этап 4): frontend не имеет доступа
к data_net, где живут PostgreSQL/Redis/RabbitMQ.
"""
import os
import requests
from flask import (Flask, render_template, request, redirect,
                   url_for, make_response, flash)

AUTH_URL  = os.getenv("AUTH_URL", "http://auth-service:8000")
POSTS_URL = os.getenv("POSTS_URL", "http://posts-service:8000")
HTTP_TIMEOUT = float(os.getenv("HTTP_TIMEOUT", "5"))

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET", "frontend-secret")


def get_token():
    return request.cookies.get("token")


@app.get("/")
def index():
    posts, stats, cache_state = [], 0, "-"
    try:
        r = requests.get(f"{POSTS_URL}/posts", timeout=HTTP_TIMEOUT)
        posts = r.json()
        cache_state = r.headers.get("X-Cache", "-")
    except Exception as e:  # noqa: BLE001
        flash(f"Сервис постов недоступен: {e}")
    try:
        stats = requests.get(f"{POSTS_URL}/stats",
                             timeout=HTTP_TIMEOUT).json().get("posts_created_events", 0)
    except Exception:  # noqa: BLE001
        pass
    username = request.cookies.get("username")
    return render_template("index.html", posts=posts, stats=stats,
                           cache_state=cache_state, username=username)


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        payload = {"username": request.form.get("username"),
                   "password": request.form.get("password")}
        try:
            r = requests.post(f"{AUTH_URL}/register", json=payload, timeout=HTTP_TIMEOUT)
            if r.status_code == 201:
                flash("Регистрация успешна, войдите.")
                return redirect(url_for("login"))
            flash(r.json().get("error", "Ошибка регистрации"))
        except Exception as e:  # noqa: BLE001
            flash(f"auth-service недоступен: {e}")
    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        payload = {"username": request.form.get("username"),
                   "password": request.form.get("password")}
        try:
            r = requests.post(f"{AUTH_URL}/login", json=payload, timeout=HTTP_TIMEOUT)
            if r.status_code == 200:
                data = r.json()
                resp = make_response(redirect(url_for("index")))
                # httponly-cookie — токен недоступен из JS
                resp.set_cookie("token", data["token"], httponly=True, samesite="Lax")
                resp.set_cookie("username", data["username"], samesite="Lax")
                return resp
            flash(r.json().get("error", "Ошибка входа"))
        except Exception as e:  # noqa: BLE001
            flash(f"auth-service недоступен: {e}")
    return render_template("login.html")


@app.get("/logout")
def logout():
    token = get_token()
    if token:
        try:
            requests.post(f"{AUTH_URL}/logout", json={"token": token}, timeout=HTTP_TIMEOUT)
        except Exception:  # noqa: BLE001
            pass
    resp = make_response(redirect(url_for("index")))
    resp.delete_cookie("token")
    resp.delete_cookie("username")
    return resp


@app.route("/new", methods=["GET", "POST"])
def new_post():
    token = get_token()
    if not token:
        flash("Войдите, чтобы публиковать посты.")
        return redirect(url_for("login"))
    if request.method == "POST":
        payload = {"title": request.form.get("title"),
                   "body": request.form.get("body")}
        try:
            r = requests.post(f"{POSTS_URL}/posts", json=payload,
                              headers={"Authorization": f"Bearer {token}"},
                              timeout=HTTP_TIMEOUT)
            if r.status_code == 201:
                flash("Пост опубликован.")
                return redirect(url_for("index"))
            flash(r.json().get("error", "Ошибка публикации"))
        except Exception as e:  # noqa: BLE001
            flash(f"posts-service недоступен: {e}")
    return render_template("new_post.html")


@app.get("/health")
def health():
    return {"status": "ok", "service": "frontend"}, 200


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000)
