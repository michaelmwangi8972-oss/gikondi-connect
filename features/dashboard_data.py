from datetime import timedelta

from sqlalchemy import or_


def register(ctx):
    app, db, Member = ctx.app, ctx.db, ctx.Member

    def model(name):
        # Other feature files load in their own order, so find models lazily.
        for mapper in db.Model.registry.mappers:
            if mapper.class_.__name__ == name:
                return mapper.class_
        return None

    def latest_listings(limit=3):
        Listing = model("Listing")
        if Listing is None:
            return []
        return Listing.query.join(
            Member, Member.id == Listing.seller_id
        ).filter(
            Listing.status == "active", Member.status == "active"
        ).order_by(Listing.created_at.desc()).limit(limit).all()

    def open_campaigns(limit=3):
        Campaign = model("Campaign")
        if Campaign is None:
            return []
        today = (ctx.utcnow() + timedelta(hours=3)).date()
        return Campaign.query.filter(
            Campaign.status == "active",
            or_(Campaign.deadline.is_(None), Campaign.deadline >= today),
        ).order_by(Campaign.created_at.desc()).limit(limit).all()

    app.jinja_env.globals["latest_listings"] = latest_listings
    app.jinja_env.globals["open_campaigns"] = open_campaigns