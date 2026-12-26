"""WebRTC with one of the mower's cameras: the browser's offer goes to the mower by WHEP, the picture then goes from the
mower straight to the browser."""

from __future__ import annotations

import logging
from ssl import SSLContext
from urllib.parse import urljoin

import aiohttp
from homeassistant.exceptions import HomeAssistantError
from webrtc_models import RTCIceCandidateInit
from yarl import URL

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

TIMEOUT = aiohttp.ClientTimeout(total=10)
SDP = "application/sdp"
FRAGMENT = "application/trickle-ice-sdpfrag"


def fragment(offer: str, candidate: RTCIceCandidateInit) -> str | None:
    """A candidate of the browser as an SDP fragment (RFC 8840) with the offer's credentials, None for one of a media
    the offer doesn't have."""
    lines = offer.splitlines()

    def value(key: str) -> str | None:
        return next((line[len(key) :] for line in lines if line.startswith(key)), None)

    # each media of the offer: its m= line and its mid
    media: list[list[str | None]] = []
    for line in lines:
        if line.startswith("m="):
            media.append([line, None])
        elif line.startswith("a=mid:") and media:
            media[-1][1] = line[len("a=mid:") :]
    index = candidate.sdp_m_line_index
    if candidate.sdp_mid is not None:
        found = next((m for m in media if m[1] == candidate.sdp_mid), None)
    else:
        found = media[index] if index is not None and index < len(media) else None
    ufrag, pwd = value("a=ice-ufrag:"), value("a=ice-pwd:")
    if found is None or found[1] is None or not ufrag or not pwd:
        return None
    return "\r\n".join(
        (f"a=ice-ufrag:{ufrag}", f"a=ice-pwd:{pwd}", found[0], f"a=mid:{found[1]}", f"a={candidate.candidate}", "")
    )


class Whep:
    """One viewer's session with the mower, from the offer until it's closed: it frees one of the mower's places."""

    def __init__(self, http: aiohttp.ClientSession, offer: str, ssl: SSLContext | bool = True) -> None:
        self._http = http
        # what checks the mower's key on an encrypted connection
        self._ssl = ssl
        self._offer = offer
        # where the session is at the mower, once it answered
        self._location: str | None = None
        # the browser's candidates until the browser has the answer, None from then on
        self._waiting: list[RTCIceCandidateInit] | None = []
        self._closed = False

    async def async_answer(self, url: str) -> str:
        """The mower's answer to the offer, the candidates that came meanwhile wait for async_flush. Raises
        HomeAssistantError when there is none."""
        try:
            async with self._http.post(
                url,
                data=self._offer,
                headers={"Content-Type": SDP},
                timeout=TIMEOUT,
                allow_redirects=False,
                ssl=self._ssl,
            ) as response:
                answer = await response.text()
                location = response.headers.get("Location")
                if response.status != 201 or not answer.startswith("v=0"):
                    _LOGGER.debug("No answer to the offer: %s %s", response.status, answer[:200])
                    raise HomeAssistantError(translation_domain=DOMAIN, translation_key="camera_no_picture")
        except (aiohttp.ClientError, TimeoutError) as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="camera_no_picture") from err
        # the session's place, only at the mower that answered
        joined = urljoin(url, location) if location else None
        self._location = joined if joined and URL(joined).origin() == URL(url).origin() else None
        if self._closed:
            # the viewer left while the mower answered
            await self.async_close()
        return answer

    async def async_flush(self) -> None:
        """Passes on the browser's candidates that came before the answer."""
        waiting, self._waiting = self._waiting or [], None
        for candidate in waiting:
            await self.async_candidate(candidate)

    async def async_candidate(self, candidate: RTCIceCandidateInit) -> None:
        """Passes one of the browser's candidates on to the mower."""
        # an empty one only says the browser has no more
        if not candidate.candidate:
            return
        if self._waiting is not None:
            self._waiting.append(candidate)
            return
        if self._location is None or (body := fragment(self._offer, candidate)) is None:
            return
        try:
            async with self._http.patch(
                self._location,
                data=body,
                headers={"Content-Type": FRAGMENT},
                timeout=TIMEOUT,
                allow_redirects=False,
                ssl=self._ssl,
            ) as response:
                if response.status >= 300:
                    _LOGGER.debug("The mower took no candidate: %s", response.status)
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.debug("A candidate didn't reach the mower: %s", err)

    async def async_close(self) -> None:
        """Ends the session at the mower."""
        self._closed = True
        location, self._location = self._location, None
        if location is None:
            return
        try:
            async with self._http.delete(
                location, timeout=TIMEOUT, allow_redirects=False, ssl=self._ssl
            ):
                pass
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.debug("The session's end didn't reach the mower: %s", err)
