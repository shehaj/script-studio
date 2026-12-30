"""Starts the app and finds out who is using it."""

import streamlit as st
from sqlalchemy import create_engine

from kpi_studio.access import load_access
from kpi_studio.config import load_settings
from kpi_studio.demo import demo_studio
from kpi_studio.service import Studio


@st.cache_resource(show_spinner="Starting...")
def start():
    settings = load_settings()
    access = load_access(settings.access_file)
    if settings.demo:
        return settings, demo_studio(access)
    engine = create_engine(settings.app_database_url, pool_pre_ping=True, hide_parameters=True)
    # The database user must be read-only too. This is a second lock on the same door.
    data_engine = create_engine(settings.data_database_url, pool_pre_ping=True, hide_parameters=True,
                                connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=60000"})
    return settings, Studio(engine, data_engine, access, (settings.runner_url, settings.runner_token))


def current_user(settings, studio, place):
    """The signed-in user. Stops the page if there is none."""
    user = pick_demo_user(studio, place) if settings.demo else signed_in_user(studio, place)
    if st.session_state.get("user") != user.email:
        # Never carry one person's drafts or results over to another.
        for key in list(st.session_state):
            if key != "demo_user":
                del st.session_state[key]
        st.session_state["user"] = user.email
        studio.log_login(user)
    return user


def pick_demo_user(studio, place):
    users = {f"{u.name} ({u.role})": u for u in studio.access.users.values()}
    return users[place.selectbox("Demo user", list(users), key="demo_user",
                                 help="In production this is the company login.")]


def signed_in_user(studio, place):
    if "auth" not in st.secrets:
        st.error("Login is not configured. See the README.")
        st.stop()
    if not st.user.is_logged_in:
        st.write("Sign in with your company account to continue.")
        st.button("Sign in", type="primary", on_click=st.login)
        st.stop()
    email = st.user.get("email")
    user = None if st.user.get("email_verified") is False else studio.access.find_user(email)
    if user is None:
        st.error(f"{email or 'This account'} doesn't have access. Ask the KPI Studio owner to add you.")
        st.button("Sign out", on_click=st.logout)
        st.stop()
    place.caption(f"{user.name} · {user.role}")
    place.button("Sign out", on_click=st.logout)
    return user
