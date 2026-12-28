"""What one e2e stack is called and where it answers."""

from fork_stack_settings import ForkStackSettings


class StackAddresses:
    """The names and URLs that follow from the stack's name and API port."""

    def __init__(self, settings: ForkStackSettings) -> None:
        self.compose_project = f"pay-7331-{settings.stack_name}"
        # Its own tag: a build here must not replace the image the pay-7331 stack restarts from.
        self.backend_image = f"pay-7331-backend:{settings.stack_name}"
        self.webhook_receiver_container = f"{self.compose_project}-webhook-receiver"
        # localhost, not 127.0.0.1: its host is the passkey RP id, which cannot be an IP address. The HTTP client still
        # talks to 127.0.0.1, where compose publishes the port; the Origin header carries this.
        self.public_base_url = f"http://localhost:{settings.api_port}"
        self.api_url = f"http://127.0.0.1:{settings.api_port}/api/v1"
