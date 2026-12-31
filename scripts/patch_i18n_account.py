# -*- coding: utf-8 -*-
"""往 i18n.js 的 9 个语言块中补齐账号登录相关文案。

在每个语言块的 registerTab 行之后插入 accountTab / accountLoginTitle /
accountLoginSub / accountLoginSubmit，在 registerSubmit 行之后插入
accountNameLabel / accountNamePlaceholder / accountPasswordLabel /
accountPasswordPlaceholder / accountCredentialsRequired / accountLoginFailed。

从后往前插入，避免行号偏移导致插错位置。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
I18N = ROOT / "frontend" / "i18n.js"

# 每种语言的新增文案
TEXTS: dict[str, dict[str, str]] = {
    "zh-CN": {
        "accountTab": "账号登录",
        "accountLoginTitle": "账号密码登录",
        "accountLoginSub": "使用管理员分配的账号进入客服系统",
        "accountLoginSubmit": "登录",
        "accountNameLabel": "账号",
        "accountNamePlaceholder": "请输入账号",
        "accountPasswordLabel": "密码",
        "accountPasswordPlaceholder": "请输入密码",
        "accountCredentialsRequired": "请输入账号和密码。",
        "accountLoginFailed": "账号或密码错误。",
    },
    "zh-TW": {
        "accountTab": "帳號登入",
        "accountLoginTitle": "帳號密碼登入",
        "accountLoginSub": "使用管理員分配的帳號進入客服系統",
        "accountLoginSubmit": "登入",
        "accountNameLabel": "帳號",
        "accountNamePlaceholder": "請輸入帳號",
        "accountPasswordLabel": "密碼",
        "accountPasswordPlaceholder": "請輸入密碼",
        "accountCredentialsRequired": "請輸入帳號和密碼。",
        "accountLoginFailed": "帳號或密碼錯誤。",
    },
    "en": {
        "accountTab": "Account",
        "accountLoginTitle": "Sign in with account",
        "accountLoginSub": "Use the account issued by the administrator",
        "accountLoginSubmit": "Sign in",
        "accountNameLabel": "Account",
        "accountNamePlaceholder": "Enter your account",
        "accountPasswordLabel": "Password",
        "accountPasswordPlaceholder": "Enter your password",
        "accountCredentialsRequired": "Please enter both account and password.",
        "accountLoginFailed": "Incorrect account or password.",
    },
    "ja": {
        "accountTab": "アカウント",
        "accountLoginTitle": "アカウントでログイン",
        "accountLoginSub": "管理者から発行されたアカウントでログインします",
        "accountLoginSubmit": "ログイン",
        "accountNameLabel": "アカウント",
        "accountNamePlaceholder": "アカウントを入力",
        "accountPasswordLabel": "パスワード",
        "accountPasswordPlaceholder": "パスワードを入力",
        "accountCredentialsRequired": "アカウントとパスワードを入力してください。",
        "accountLoginFailed": "アカウントまたはパスワードが正しくありません。",
    },
    "ko": {
        "accountTab": "계정",
        "accountLoginTitle": "계정 로그인",
        "accountLoginSub": "관리자가 발급한 계정으로 고객센터에 접속합니다",
        "accountLoginSubmit": "로그인",
        "accountNameLabel": "계정",
        "accountNamePlaceholder": "계정을 입력하세요",
        "accountPasswordLabel": "비밀번호",
        "accountPasswordPlaceholder": "비밀번호를 입력하세요",
        "accountCredentialsRequired": "계정과 비밀번호를 입력하세요.",
        "accountLoginFailed": "계정 또는 비밀번호가 올바르지 않습니다.",
    },
    "fr": {
        "accountTab": "Compte",
        "accountLoginTitle": "Connexion par compte",
        "accountLoginSub": "Utilisez le compte fourni par l'administrateur",
        "accountLoginSubmit": "Se connecter",
        "accountNameLabel": "Compte",
        "accountNamePlaceholder": "Saisissez votre compte",
        "accountPasswordLabel": "Mot de passe",
        "accountPasswordPlaceholder": "Saisissez votre mot de passe",
        "accountCredentialsRequired": "Veuillez saisir le compte et le mot de passe.",
        "accountLoginFailed": "Compte ou mot de passe incorrect.",
    },
    "de": {
        "accountTab": "Konto",
        "accountLoginTitle": "Mit Konto anmelden",
        "accountLoginSub": "Verwenden Sie das vom Administrator vergebene Konto",
        "accountLoginSubmit": "Anmelden",
        "accountNameLabel": "Konto",
        "accountNamePlaceholder": "Konto eingeben",
        "accountPasswordLabel": "Passwort",
        "accountPasswordPlaceholder": "Passwort eingeben",
        "accountCredentialsRequired": "Bitte Konto und Passwort eingeben.",
        "accountLoginFailed": "Konto oder Passwort ist falsch.",
    },
    "es": {
        "accountTab": "Cuenta",
        "accountLoginTitle": "Iniciar sesión con cuenta",
        "accountLoginSub": "Use la cuenta proporcionada por el administrador",
        "accountLoginSubmit": "Iniciar sesión",
        "accountNameLabel": "Cuenta",
        "accountNamePlaceholder": "Introduzca su cuenta",
        "accountPasswordLabel": "Contraseña",
        "accountPasswordPlaceholder": "Introduzca su contraseña",
        "accountCredentialsRequired": "Introduzca la cuenta y la contraseña.",
        "accountLoginFailed": "Cuenta o contraseña incorrecta.",
    },
    "ru": {
        "accountTab": "Аккаунт",
        "accountLoginTitle": "Вход по аккаунту",
        "accountLoginSub": "Используйте аккаунт, выданный администратором",
        "accountLoginSubmit": "Войти",
        "accountNameLabel": "Аккаунт",
        "accountNamePlaceholder": "Введите аккаунт",
        "accountPasswordLabel": "Пароль",
        "accountPasswordPlaceholder": "Введите пароль",
        "accountCredentialsRequired": "Введите аккаунт и пароль.",
        "accountLoginFailed": "Неверный аккаунт или пароль.",
    },
}

# 插入位置：registerTab 行之后 / registerSubmit 行之后
AFTER_REGISTER_TAB = ["accountTab", "accountLoginTitle", "accountLoginSub", "accountLoginSubmit"]
AFTER_REGISTER_SUBMIT = [
    "accountNameLabel", "accountNamePlaceholder", "accountPasswordLabel",
    "accountPasswordPlaceholder", "accountCredentialsRequired", "accountLoginFailed",
]


def main() -> int:
    src = I18N.read_text(encoding="utf-8")
    lines = src.split("\n")

    # 找出每个语言块的起止行
    lang_starts: list[tuple[str, int]] = []
    for idx, line in enumerate(lines):
        m = re.match(r'^\s{2}"([a-zA-Z-]+)":\s*\{\s*$', line)
        if m:
            lang_starts.append((m.group(1), idx))
    if not lang_starts:
        print("[失败] 未在 i18n.js 中找到语言块")
        return 1

    # 语言块区间
    blocks: list[tuple[str, int, int]] = []
    for i, (lang, start) in enumerate(lang_starts):
        end = lang_starts[i + 1][1] if i + 1 < len(lang_starts) else len(lines)
        blocks.append((lang, start, end))

    # 从后往前处理，避免行号偏移
    for lang, start, end in reversed(blocks):
        if lang not in TEXTS:
            continue
        texts = TEXTS[lang]
        block = lines[start:end]

        # 找 registerSubmit 行
        idx_submit = None
        for i, line in enumerate(block):
            if re.match(r"^\s*registerSubmit:\s*", line):
                idx_submit = i
                break
        if idx_submit is None:
            print(f"[跳过] {lang}: 未找到 registerSubmit")
            continue

        indent = re.match(r"^(\s*)", block[idx_submit]).group(1)
        extra = [f'{indent}{k}: "{texts[k]}",' for k in AFTER_REGISTER_SUBMIT]
        # registerSubmit 之后原本紧跟的下一行要去掉多余逗号，这里改为在其后插入
        block[idx_submit + 1:idx_submit + 1] = extra

        # 找 registerTab 行
        idx_tab = None
        for i, line in enumerate(block):
            if re.match(r"^\s*registerTab:\s*", line):
                idx_tab = i
                break
        if idx_tab is None:
            print(f"[跳过] {lang}: 未找到 registerTab")
            continue
        extra2 = [f'{indent}{k}: "{texts[k]}",' for k in AFTER_REGISTER_TAB]
        block[idx_tab + 1:idx_tab + 1] = extra2

        lines[start:end] = block

    I18N.write_text("\n".join(lines), encoding="utf-8")
    print(f"[完成] 已为 {len(TEXTS)} 种语言补齐账号登录文案")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
