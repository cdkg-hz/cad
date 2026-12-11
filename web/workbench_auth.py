"""Sign-in for the workbench's shared deployment account."""

from datetime import timedelta
from hashlib import sha256
import os
from secrets import token_bytes

from flask import jsonify, redirect, render_template, request, session, url_for
from flask.sessions import SecureCookieSessionInterface
from werkzeug.security import check_password_hash, generate_password_hash


class WorkbenchSessionInterface(SecureCookieSessionInterface):
    def get_cookie_name(self, app):
        # The browser's cookie scope does not distinguish ports on the same host.
        address = sha256(request.host.lower().encode()).hexdigest()[:16]
        return f'{super().get_cookie_name(app)}_{address}'


def credentials_from_environment():
    password = os.environ.get('FOLD_DESK_PASSWORD', '')
    if not password.strip():
        raise SystemExit('请先设置 FOLD_DESK_PASSWORD，再启动折序工作台。')
    username = os.environ.get('FOLD_DESK_USERNAME', '').strip() or 'admin'
    return username, password


def register(app, credentials):
    username, password = credentials
    password_hash = generate_password_hash(password)
    app.session_interface = WorkbenchSessionInterface()
    app.config.update(
        SECRET_KEY=token_bytes(32),
        SESSION_COOKIE_NAME='fold_desk_session',
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Lax',
        SESSION_REFRESH_EACH_REQUEST=False,
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    )

    @app.before_request
    def require_login():
        if request.endpoint in ('login', 'health') or session.get('signed_in') is True:
            return
        browser_navigation = request.method in ('GET', 'HEAD') and request.headers.get('Sec-Fetch-Mode') == 'navigate'
        if request.path.startswith('/api/') and not browser_navigation:
            return jsonify(error='请先登录。'), 401
        return redirect(url_for('login'))

    @app.after_request
    def prevent_cached_workbench_responses(response):
        if request.endpoint != 'health':
            response.cache_control.no_store = True
        return response

    @app.route('/login', methods=['GET', 'POST'])
    def login():
        if session.get('signed_in') is True:
            return redirect(url_for('home'))
        if request.method != 'POST':
            return render_template('login.html')
        supplied_username = request.form.get('username', '').strip()
        supplied_password = request.form.get('password', '')
        if supplied_username != username or not check_password_hash(password_hash, supplied_password):
            return render_template('login.html', error='账号或密码错误。'), 401
        session.clear()
        session.permanent = True
        session['signed_in'] = True
        return redirect(url_for('home'), code=303)

    @app.post('/logout')
    def logout():
        session.clear()
        return redirect(url_for('login'), code=303)
