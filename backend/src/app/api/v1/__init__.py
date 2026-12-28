from fastapi import APIRouter

from .briefing import router as briefing_router
from .conversations import router as conversations_router
from .feed import router as feed_router
from .goals import router as goals_router
from .integrations_google import router as integrations_google_router
from .integrations_notion import router as integrations_notion_router
from .integrations_status import router as integrations_status_router
from .login import router as login_router
from .logout import router as logout_router
from .memory import router as memory_router
from .notifications import router as notifications_router
from .oauth_google import router as oauth_google_router
from .onboarding import router as onboarding_router
from .password_reset import router as password_reset_router
from .ready import router as ready_router
from .refresh import router as refresh_router
from .stream import router as stream_router
from .tasks import router as tasks_router
from .telegram_link import router as telegram_link_router
from .usage import router as usage_router
from .users import router as users_router
from .webhooks_google_calendar import router as webhooks_google_calendar_router
from .webhooks_notion import router as webhooks_notion_router
from .webhooks_telegram import router as webhooks_telegram_router

router = APIRouter(prefix="/v1")
router.include_router(ready_router)
router.include_router(login_router)
router.include_router(refresh_router)
router.include_router(logout_router)
router.include_router(password_reset_router)
router.include_router(oauth_google_router)
router.include_router(users_router)
router.include_router(memory_router)
router.include_router(integrations_google_router)
router.include_router(webhooks_google_calendar_router)
router.include_router(onboarding_router)
router.include_router(telegram_link_router)
router.include_router(webhooks_telegram_router)
router.include_router(integrations_notion_router)
router.include_router(integrations_status_router)
router.include_router(webhooks_notion_router)
router.include_router(tasks_router)
router.include_router(goals_router)
router.include_router(feed_router)
router.include_router(conversations_router)
router.include_router(stream_router)
router.include_router(briefing_router)
router.include_router(notifications_router)
router.include_router(usage_router)
