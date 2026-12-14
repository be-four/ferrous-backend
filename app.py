from ferrous.api import create_app
from ferrous.control import control_page

app = create_app()
app.add_api_route("/ferrous-control.html", control_page, methods=["GET"], include_in_schema=False)
app.add_api_route("/control", control_page, methods=["GET"], include_in_schema=False)
