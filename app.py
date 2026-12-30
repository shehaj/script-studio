"""KPI Studio. Start with: streamlit run app.py"""

import streamlit as st

from kpi_studio import screens
from kpi_studio.errors import StudioError
from kpi_studio.session import current_user, start

st.set_page_config(page_title="KPI Studio", page_icon="📈", layout="wide")
try:
    settings, studio = start()
except StudioError as e:
    st.error(str(e))
    st.stop()

title, who = st.columns([3, 1], vertical_alignment="bottom")
title.title("KPI Studio")
user = current_user(settings, studio, who)
screens.show(settings, studio, user)
