from flask import render_template


def register(ctx):
    @ctx.app.route("/rules")
    def rules():
        return render_template("rules.html")