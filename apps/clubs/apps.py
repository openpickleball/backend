from django.apps import AppConfig


class ClubsConfig(AppConfig):
    name = "apps.clubs"
    label = "clubs"
    verbose_name = "Clubs and organizers"

    def ready(self) -> None:
        from corsheaders.signals import check_request_enabled

        from apps.clubs.cors import allow_listing_origin

        # The public Organizer listing's two origins (#539, ADR 0124).
        check_request_enabled.connect(
            allow_listing_origin, dispatch_uid="clubs_organizer_listing_cors"
        )
