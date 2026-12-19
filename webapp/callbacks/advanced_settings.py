from dash import Input, Output, State


def callbacks(app):
    app.clientside_callback(
        """
        function(nToggle, nRailToggle, nClose, nCloseBottom, nNexia, style) {
            var ctx = window.dash_clientside && window.dash_clientside.callback_context;
            var nu = window.dash_clientside ? window.dash_clientside.no_update : null;
            if (!ctx || !ctx.triggered || !ctx.triggered.length) {
                return [nu, nu, nu, nu];
            }
            var buttonId = (ctx.triggered[0].prop_id || "").split(".")[0];
            var currentDisplay = (style && style.display) ? style.display : "none";
            var newDisplay;
            var tooltipVisible;
            if (buttonId === "close-advanced-settings-btn" || buttonId === "close-advanced-settings-btn-bottom") {
                newDisplay = "none";
                tooltipVisible = false;
            } else if (buttonId === "nexia-connection-btn" || currentDisplay === "none") {
                newDisplay = "block";
                tooltipVisible = true;
            } else {
                newDisplay = "none";
                tooltipVisible = false;
            }
            return [
                {"display": newDisplay},
                {"placement": "bottom", "always_visible": tooltipVisible},
                {"placement": "bottom", "always_visible": tooltipVisible},
                buttonId === "nexia-connection-btn" ? "tab-llm" : nu
            ];
        }
        """,
        Output("advanced-settings-collapse", "style"),
        Output("max-edges", "tooltip"),
        Output("max-articles", "tooltip"),
        Output("advanced-settings-tabs", "active_tab"),
        Input("advanced-settings-btn", "n_clicks"),
        Input("sidebar-rail-settings-btn", "n_clicks"),
        Input("close-advanced-settings-btn", "n_clicks"),
        Input("close-advanced-settings-btn-bottom", "n_clicks"),
        Input("nexia-connection-btn", "n_clicks"),
        State("advanced-settings-collapse", "style"),
        prevent_initial_call=True,
    )
