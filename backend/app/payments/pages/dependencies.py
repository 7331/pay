from typing import Annotated

from fastapi import Depends

from app.lifespan.dependencies import ResourcesDependency
from app.payments.pages.app_page_responder import AppPageResponder


def get_app_page_responder(resources: ResourcesDependency) -> AppPageResponder:
    return AppPageResponder(sandbox=resources.sandbox, sandbox_page_reader=resources.sandbox_page_reader)


AppPageResponderDependency = Annotated[AppPageResponder, Depends(get_app_page_responder)]
