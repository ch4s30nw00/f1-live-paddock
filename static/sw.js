// 알림 표시 전용 서비스 워커. 안드로이드는 페이지가 직접 알림을 띄울 수 없어 이것을 거친다.
// fetch 를 가로채지 않는다 — 화면과 데이터의 캐시는 서버의 Cache-Control 이 정한다.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));

self.addEventListener('notificationclick', e => {
    e.notification.close();
    const path = (e.notification.data || {}).path || '/';
    e.waitUntil((async () => {
        const open = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
        if (open.length) return open[0].focus();             // 열려 있는 화면은 보던 곳 그대로 앞으로
        return self.clients.openWindow(path);
    })());
});
