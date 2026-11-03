# app.core.config.database.seaweed_async.py
import aiohttp
from typing import Optional, Tuple
from loguru import logger


class SeaweedFSManager:
    def __init__(self, master_url: str):
        self.master_url = master_url.rstrip("/")
        self._session: Optional[aiohttp.ClientSession] = None
        self._cache = {}

    async def start(self):
        """Безопасная инициализация сессии. Можно вызывать повторно."""
        if not self._session or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=30),
                raise_for_status=True,
            )
            logger.debug("SeaweedFSManager: aiohttp сессия успешно открыта")

    async def stop(self):
        """Цивилизованное закрытие сессии."""
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None
            logger.debug("SeaweedFSManager: aiohttp сессия закрыта")

    def _format_url(self, url: str) -> str:
        return f"http://{url}" if not url.startswith("http") else url

    async def _ensure_session(self):
        """Внутренний защитный метод: гарантирует, что сессия активна перед запросом."""
        if not self._session or self._session.closed:
            await self.start()

    async def assign(self) -> Tuple[str, str]:
        await self._ensure_session()  # Защита
        url = f"{self.master_url}/dir/assign"
        try:
            async with self._session.get(url) as r:
                data = await r.json()
                return data["fid"], self._format_url(data["url"])
        except aiohttp.ClientResponseError as e:
            logger.error(
                f"Seaweed Error: Status={e.status}, Method={e.method}, URL={e.url}"
            )
            raise
        except Exception as e:
            logger.error(f"Unexpected error in assign: {type(e)} - {e}")
            raise

    async def upload(self, file_data: bytes) -> str:
        await self._ensure_session()
        fid, vol_url = await self.assign()
        async with self._session.post(f"{vol_url}/{fid}", data=file_data):
            return fid

    async def get_url(self, fid: str) -> str:
        await self._ensure_session()
        vid = fid.split(",")[0]
        if vid not in self._cache:
            async with self._session.get(
                f"{self.master_url}/dir/lookup?volumeId={vid}"
            ) as r:
                locs = (await r.json()).get("locations")
                if not locs:
                    raise RuntimeError(f"Volume {vid} not found")
                self._cache[vid] = self._format_url(locs[0]["url"])
        return f"{self._cache[vid]}/{fid}"

    async def download(self, fid: str) -> bytes:
        await self._ensure_session()
        url = await self.get_url(fid)
        async with self._session.get(url) as r:
            return await r.read()

    async def delete(self, fid: str):
        await self._ensure_session()
        try:
            url = await self.get_url(fid)
            async with self._session.delete(url) as r:
                return r.status in (202, 204, 404)
        except aiohttp.ClientResponseError as e:
            if e.status == 404:
                return True
            raise

    async def get_public_url(self, fid: str, internal: bool = False) -> str:
        """
        Возвращает прямую ссылку на файл.
        internal=True — для доступа внутри сети (Docker/K8s)
        internal=False — для внешних пользователей (если настроены пробросы портов)
        """
        vid = fid.split(",")[0]
        # Используем существующую логику получения URL из кэша или через lookup
        base_url = await self._get_volume_base_url(vid)
        return f"{base_url}/{fid}"

    async def _get_volume_base_url(self, vid: str) -> str:
        await self._ensure_session()
        if vid not in self._cache:
            async with self._session.get(
                f"{self.master_url}/dir/lookup?volumeId={vid}"
            ) as r:
                locs = (await r.json()).get("locations")
                if not locs:
                    raise RuntimeError(f"Volume {vid} not found")
                self._cache[vid] = self._format_url(locs[0]["url"])
        return self._cache[vid]


sw_manager = SeaweedFSManager(master_url="http://seaweedfs_master:9333")
