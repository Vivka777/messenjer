import flet as ft
import json
import uuid
import urllib.request
import time
import sys
import os
import hashlib
import subprocess
import threading

DISCORD_BOT_TOKEN = os.getenv("HAN_BOT_TOKEN", "")
BRIDGE_CHANNEL_ID = os.getenv("HAN_BRIDGE_ID", "")

def get_bridge_url():
    return f"https://discord.com/api/v10/channels/{BRIDGE_CHANNEL_ID}/messages"

def get_hwid():
    try:
        if sys.platform == "win32":
            cmd = "wmic bios get serialnumber"
            output = subprocess.check_output(cmd, shell=True).decode()
            hwid_str = output.split('\n')[1].strip()
        else:
            if os.path.exists("/etc/machine-id"):
                with open("/etc/machine-id", "r") as f:
                    hwid_str = f.read().strip()
            else:
                hwid_str = os.uname()[1]
        return hashlib.sha256(hwid_str.encode()).hexdigest()
    except Exception:
        return "device_unknown"

def bridge_rpc(payload: dict, timeout: float = 10.0):
    if not DISCORD_BOT_TOKEN or not BRIDGE_CHANNEL_ID:
        return None, "Не настроены параметры подключения"

    req_id = str(uuid.uuid4())[:12]
    payload["req_id"] = req_id
    api_base = get_bridge_url()

    headers = {
        "Authorization": f"Bot {DISCORD_BOT_TOKEN}",
        "Content-Type": "application/json",
        "User-Agent": "DiscordBot (https://hanmessenger.local, 1.0)"
    }

    try:
        body = json.dumps({"content": f"REQ:{json.dumps(payload, ensure_ascii=False)}"}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(api_base, headers=headers, data=body, method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            sent_msg = json.loads(resp.read().decode("utf-8"))
            after_id = sent_msg.get("id")
    except Exception as e:
        return None, f"Ошибка сети: {e}"

    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(0.5)
        try:
            poll_url = f"{api_base}?after={after_id}&limit=10"
            poll_req = urllib.request.Request(poll_url, headers=headers, method="GET")
            with urllib.request.urlopen(poll_req, timeout=5) as resp:
                msgs = json.loads(resp.read().decode("utf-8"))
                for m in msgs:
                    txt = m.get("content", "")
                    if txt.startswith("RESP:"):
                        data = json.loads(txt[5:])
                        if data.get("req_id") == req_id:
                            try:
                                del_req = urllib.request.Request(f"{api_base}/{m['id']}", headers=headers, method="DELETE")
                                urllib.request.urlopen(del_req, timeout=3)
                            except Exception:
                                pass
                            if data.get("status") == "ok":
                                return data, None
                            return None, data.get("detail", "Ошибка сервера")
        except Exception:
            pass

    return None, "Сервер не отвечает"

def main(page: ft.Page):
    page.title = "HAN Messenger"
    page.theme_mode = ft.ThemeMode.DARK
    page.bgcolor = "#000000"
    page.window_width = 960
    page.window_height = 700
    page.padding = 0

    if os.path.exists("logo.png"):
        page.window_icon = "logo.png"

    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.user32.SetWindowDisplayAffinity(ctypes.windll.user32.GetForegroundWindow(), 1)
        except Exception:
            pass

    session = {"token": None, "username": None, "display_name": None}
    active_target = "saved"
    last_msg_id = 0
    my_hwid = get_hwid()

    msg_column = ft.Column(scroll=ft.ScrollMode.AUTO, expand=True, spacing=6)
    chat_title = ft.Text("⭐ Избранное", size=17, weight="bold")
    msg_input = ft.TextField(
        hint_text="Написать сообщение...",
        expand=True,
        border_color="#333333",
        bgcolor="#111111",
        dense=True
    )
    user_search_input = ft.TextField(
        hint_text="Поиск по @юзеру...",
        dense=True,
        border_color="#333333",
        bgcolor="#111111"
    )
    dialogs_column = ft.Column(spacing=4, scroll=ft.ScrollMode.AUTO, expand=True)

    def render_msg(sender, content, ts=""):
        is_me = sender == session["username"]
        bubble_color = "#1E1E24" if is_me else "#121215"
        align = ft.MainAxisAlignment.END if is_me else ft.MainAxisAlignment.START
        sender_label = "Вы" if is_me else f"@{sender}"
        time_str = ts if len(ts) > 15 else ""

        card = ft.Container(
            bgcolor=bubble_color,
            border_radius=10,
            padding=10,
            width=460,
            content=ft.Column([
                ft.Row([
                    ft.Text(sender_label, size=12, weight="bold", color="#88AAFF" if is_me else "#55DDAA"),
                    ft.Text(time_str, size=10, color="#555555")
                ], alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
                ft.Text(content, size=14, color="white", selectable=True)
            ], spacing=4)
        )
        return ft.Row([card], alignment=align)

    def load_chat(target_user: str, title_label: str):
        nonlocal active_target, last_msg_id
        active_target = target_user
        last_msg_id = 0
        chat_title.value = title_label
        msg_column.controls.clear()
        page.update()

        res, err = bridge_rpc({
            "action": "get_chat",
            "target": target_user,
            "token": session["token"],
            "username": session["username"]
        })
        if res and "messages" in res:
            for m in res["messages"]:
                last_msg_id = max(last_msg_id, m.get("id", 0))
                msg_column.controls.append(render_msg(m["sender"], m["content"], m["timestamp"]))
        page.update()

    def refresh_dialogs():
        dialogs_column.controls.clear()

        fav_btn = ft.Container(
            content=ft.Row([
                ft.Icon(ft.icons.BOOKMARK, color="#FFD700", size=18),
                ft.Text("Избранное", color="white", weight="bold")
            ]),
            padding=10,
            border_radius=8,
            bgcolor="#1A1A1A" if active_target == "saved" else "transparent",
            on_click=lambda _: (load_chat("saved", "⭐ Избранное"), refresh_dialogs())
        )
        dialogs_column.controls.append(fav_btn)
        dialogs_column.controls.append(ft.Divider(color="#222222"))

        res, _ = bridge_rpc({
            "action": "get_dialogs",
            "token": session["token"],
            "username": session["username"]
        })
        if res and res.get("dialogs"):
            for d in res["dialogs"]:
                uname = d["username"]
                dname = d["display_name"]
                btn = ft.Container(
                    content=ft.Column([
                        ft.Text(dname, color="white", size=14, weight="bold"),
                        ft.Text(f"@{uname}", color="#777777", size=11)
                    ], spacing=2),
                    padding=10,
                    border_radius=8,
                    bgcolor="#1A1A1A" if active_target == uname else "transparent",
                    on_click=lambda e, u=uname, dn=dname: (load_chat(u, f"{dn} (@{u})"), refresh_dialogs())
                )
                dialogs_column.controls.append(btn)
        page.update()

    def do_user_search(e):
        q = user_search_input.value.strip().lstrip("@")
        if not q:
            refresh_dialogs()
            return

        res, _ = bridge_rpc({
            "action": "search_users",
            "q": q,
            "token": session["token"],
            "username": session["username"]
        })
        dialogs_column.controls.clear()
        dialogs_column.controls.append(ft.Text("Результаты поиска:", size=11, color="#777777"))

        if res and res.get("users"):
            for u_item in res["users"]:
                uname = u_item["username"]
                dname = u_item["display_name"]
                if uname == session["username"]:
                    label_title = "⭐ Избранное (Вы)"
                    target_key = "saved"
                else:
                    label_title = f"{dname} (@{uname})"
                    target_key = uname

                btn = ft.Container(
                    content=ft.Column([
                        ft.Text(dname, color="white", size=14, weight="bold"),
                        ft.Text(f"@{uname}", color="#55DDAA", size=11)
                    ], spacing=2),
                    padding=10,
                    border_radius=8,
                    bgcolor="#151515",
                    on_click=lambda ev, tk=target_key, lt=label_title: (
                        setattr(user_search_input, "value", ""),
                        load_chat(tk, lt),
                        refresh_dialogs()
                    )
                )
                dialogs_column.controls.append(btn)
        else:
            dialogs_column.controls.append(ft.Text("Пользователи не найдены", size=12, color="#666666"))
        page.update()

    user_search_input.on_submit = do_user_search

    def send_msg(e):
        txt = msg_input.value.strip()
        if not txt:
            return
        msg_input.value = ""
        page.update()

        res, err = bridge_rpc({
            "action": "send_message",
            "target": active_target,
            "text": txt,
            "token": session["token"],
            "username": session["username"]
        })
        if err:
            page.snack_bar = ft.SnackBar(ft.Text(f"Ошибка отправки: {err}"))
            page.snack_bar.open = True
            page.update()
        else:
            load_chat(active_target, chat_title.value)
            refresh_dialogs()

    msg_input.on_submit = send_msg

    auth_mode = {"is_register": False}

    login_in = ft.TextField(label="Логин", border_color="#333333", width=300)
    dname_in = ft.TextField(label="Отображаемое имя", border_color="#333333", width=300, visible=False)
    pass_in = ft.TextField(label="Пароль", password=True, border_color="#333333", width=300)
    submit_btn = ft.ElevatedButton("Войти", width=300, bgcolor="white", color="black")
    toggle_btn = ft.TextButton("Нет аккаунта? Зарегистрироваться")

    def toggle_mode(e):
        auth_mode["is_register"] = not auth_mode["is_register"]
        is_reg = auth_mode["is_register"]
        dname_in.visible = is_reg
        submit_btn.text = "Создать аккаунт" if is_reg else "Войти"
        toggle_btn.text = "Уже есть аккаунт? Войти" if is_reg else "Нет аккаунта? Зарегистрироваться"
        page.update()

    toggle_btn.on_click = toggle_mode

    def do_auth(e):
        u = login_in.value.strip().lstrip("@")
        p = pass_in.value.strip()
        dn = dname_in.value.strip()
        if not u or not p:
            return

        submit_btn.disabled = True
        submit_btn.text = "Подключение..."
        page.update()

        if auth_mode["is_register"]:
            payload = {
                "action": "register",
                "username": u,
                "display_name": dn or u,
                "password": p,
                "hwid": my_hwid
            }
        else:
            payload = {
                "action": "login",
                "username": u,
                "password": p,
                "hwid": my_hwid
            }

        res, err = bridge_rpc(payload)

        submit_btn.disabled = False
        submit_btn.text = "Создать аккаунт" if auth_mode["is_register"] else "Войти"

        if err:
            page.snack_bar = ft.SnackBar(ft.Text(f"Ошибка: {err}"))
            page.snack_bar.open = True
            page.update()
            return

        session["token"] = res["token"]
        session["username"] = res["username"]
        session["display_name"] = res["display_name"]
        page.client_storage.set("han_token", res["token"])
        page.client_storage.set("han_user", res["username"])
        page.client_storage.set("han_dname", res["display_name"])
        build_hub()

    submit_btn.on_click = do_auth

    auth_screen = ft.Container(
        expand=True,
        alignment=ft.alignment.center,
        content=ft.Column([
            ft.Text("HAN Messenger", size=38, weight="bold"),
            ft.Text("Защищённый обмен сообщениями", color="#666666"),
            ft.Container(height=15),
            login_in,
            dname_in,
            pass_in,
            ft.Container(height=5),
            submit_btn,
            toggle_btn
        ], horizontal_alignment="center", alignment="center")
    )

    def build_hub():
        page.clean()

        sidebar = ft.Container(
            width=260,
            bgcolor="#0A0A0A",
            padding=15,
            content=ft.Column([
                ft.Text("HAN Messenger", size=20, weight="bold"),
                ft.Text(f"@{session['username']}", size=12, color="#777777"),
                ft.Container(height=8),
                ft.Row([
                    user_search_input,
                ]),
                ft.Divider(color="#222222"),
                dialogs_column,
                ft.Divider(color="#222222"),
                ft.Text("Устройство привязано", size=10, color="#333333")
            ], expand=True)
        )

        header_bar = ft.Row([
            chat_title,
            ft.Container(expand=True),
            ft.IconButton(
                ft.icons.REFRESH,
                tooltip="Обновить чат",
                icon_color="#777777",
                on_click=lambda _: load_chat(active_target, chat_title.value)
            )
        ], alignment=ft.MainAxisAlignment.SPACE_BETWEEN)

        input_bar = ft.Row([
            msg_input,
            ft.IconButton(ft.icons.SEND, icon_color="white", on_click=send_msg)
        ])

        chat_layout = ft.Container(
            expand=True,
            padding=20,
            content=ft.Column([
                header_bar,
                ft.Divider(color="#222222"),
                msg_column,
                ft.Divider(color="#222222"),
                input_bar
            ])
        )

        wm_txt = f"@{session['username']} HAN"
        watermarks = ft.Container(
            expand=True,
            opacity=0.03,
            content=ft.Column([
                ft.Row([ft.Text(wm_txt, size=14, weight="bold") for _ in range(4)], alignment="spaceAround")
                for _ in range(10)
            ], alignment="spaceEvenly")
        )

        page.add(ft.Stack([
            watermarks,
            ft.Row([sidebar, ft.VerticalDivider(width=1, color="#1A1A1A"), chat_layout], expand=True)
        ], expand=True))

        load_chat("saved", "⭐ Избранное")
        refresh_dialogs()
        start_services()

    def start_services():
        def poll_worker():
            nonlocal last_msg_id
            ticks = 0
            while session["token"]:
                time.sleep(4)
                ticks += 1

                res, _ = bridge_rpc({
                    "action": "get_chat",
                    "target": active_target,
                    "token": session["token"],
                    "username": session["username"]
                })
                if res and "messages" in res:
                    new_msgs = [m for m in res["messages"] if m.get("id", 0) > last_msg_id]
                    if new_msgs:
                        for m in new_msgs:
                            last_msg_id = max(last_msg_id, m.get("id", 0))
                            msg_column.controls.append(render_msg(m["sender"], m["content"], m["timestamp"]))
                        page.update()

                if ticks % 5 == 0:
                    _, err = bridge_rpc({
                        "action": "verify_session",
                        "token": session["token"],
                        "username": session["username"]
                    })
                    if err and "недействительна" in err:
                        session["token"] = None
                        page.clean()
                        page.add(ft.Container(
                            expand=True,
                            bgcolor="black",
                            content=ft.Text("СЕССИЯ ЗАВЕРШЕНА", color="red", size=30),
                            alignment=ft.alignment.center
                        ))
                        page.update()
                        break

        threading.Thread(target=poll_worker, daemon=True).start()

    saved_t = page.client_storage.get("han_token")
    saved_u = page.client_storage.get("han_user")
    saved_d = page.client_storage.get("han_dname")
    if saved_t and saved_u and DISCORD_BOT_TOKEN and BRIDGE_CHANNEL_ID:
        _, err = bridge_rpc({
            "action": "verify_session",
            "token": saved_t,
            "username": saved_u
        })
        if not err:
            session["token"] = saved_t
            session["username"] = saved_u
            session["display_name"] = saved_d or saved_u
            build_hub()
            return

    page.add(auth_screen)

if __name__ == "__main__":
    ft.app(target=main)