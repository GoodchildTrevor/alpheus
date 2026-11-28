"""Dependencies shared by the API routes."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session


def get_session(request: Request) -> Iterator[Session]:
    """Open a database session for one request and close it afterwards.

    :param request: Current request; the session factory is stored in the application state.
    :return: Iterator that yields the session.
    """
    with request.app.state.session_factory() as session:
        yield session


SessionDep = Annotated[Session, Depends(get_session)]
