// ───────── 아래에서 올라오는 팝업 공통 동작 (추천 이유 · 현재 기온·CO₂) ─────────
// BottomPopup.create('explain')은 다음 요소를 씁니다:
//   #explain(창) · #explainGrip(손잡이) · #explainBody(본문) · #explainOpen(여는 막대) · #explainClose(확인 버튼)
// 여는 막대를 누르거나 위로 밀면 열리고, 손잡이·본문 맨 위에서 아래로 끌거나 바깥·확인·뒤로 가기를 누르면 닫힙니다.
// 어두운 배경(#popupBackdrop)은 모든 팝업이 함께 쓰며, 한 번에 하나만 열립니다.
const BottomPopup = (() => {
    const backdrop = byId('popupBackdrop');
    let current = null, backdropTimer;

    function create(id, {canOpen = () => true, onOpen} = {}) {
        const sheet = byId(id), grip = byId(id + 'Grip'), body = byId(id + 'Body'), peek = byId(id + 'Open');
        let drag = null, hideTimer;
        sheet.tabIndex = -1;

        const popup = {
            get isOpen() { return current === popup; },
            open() {
                if (current === popup || !canOpen()) return;
                current?.close(false);
                current = popup;
                clearTimeout(hideTimer);
                clearTimeout(backdropTimer);
                onOpen?.();
                sheet.hidden = false;
                backdrop.hidden = false;
                body.scrollTop = 0;
                void sheet.offsetHeight;   // 시작 위치(화면 아래)를 적용한 뒤 올라오게 합니다.
                sheet.classList.add('open');
                backdrop.classList.add('open');
                peek?.setAttribute('aria-expanded', 'true');
                sheet.focus({preventScroll: true});
            },
            close(restoreFocus = true) {
                if (current !== popup) return false;
                current = null;
                drag = null;
                sheet.classList.remove('open', 'dragging');
                sheet.style.transform = '';
                backdrop.classList.remove('open');
                backdrop.style.opacity = '';
                peek?.setAttribute('aria-expanded', 'false');
                hideTimer = setTimeout(() => { sheet.hidden = true; }, 320);
                backdropTimer = setTimeout(() => { if (!current) backdrop.hidden = true; }, 320);
                if (restoreFocus && peek && !peek.hidden && peek.offsetParent) peek.focus({preventScroll: true});
                return true;
            }
        };

        // 끌어내려 닫기: 손잡이는 언제나, 본문은 맨 위에서 아래로 끌 때만(위로 밀면 본문 스크롤)
        function dragStart(event, fromBody) {
            drag = {y0: event.touches[0].clientY, dy: 0, t0: Date.now(), active: !fromBody};
        }
        function dragMove(event) {
            if (!drag) return;
            const y = event.touches[0].clientY;
            if (!drag.active) {
                const moved = y - drag.y0;
                if (Math.abs(moved) < 6) return;
                if (moved < 0 || body.scrollTop > 0) { drag = null; return; }
                drag.active = true;
                drag.y0 = y;
            }
            drag.dy = Math.max(0, y - drag.y0);
            sheet.classList.add('dragging');
            sheet.style.transform = 'translateY(' + drag.dy + 'px)';
            backdrop.style.opacity = String(Math.max(.15, 1 - drag.dy / 420));
            if (event.cancelable) event.preventDefault();
        }
        function dragEnd() {
            if (!drag) return;
            const {dy, t0, active} = drag;
            drag = null;
            if (!active) return;
            sheet.classList.remove('dragging');
            sheet.style.transform = '';
            backdrop.style.opacity = '';
            if (dy > 110 || (dy > 40 && Date.now() - t0 < 250)) popup.close();
        }
        grip.addEventListener('touchstart', event => dragStart(event, false), {passive: true});
        body.addEventListener('touchstart', event => { if (body.scrollTop <= 0) dragStart(event, true); }, {passive: true});
        sheet.addEventListener('touchmove', dragMove, {passive: false});
        sheet.addEventListener('touchend', dragEnd);
        sheet.addEventListener('touchcancel', dragEnd);
        byId(id + 'Close').onclick = () => popup.close();

        // 여는 막대: 누르거나 위로 밀기
        if (peek) {
            let peekY = null;
            peek.onclick = () => popup.open();
            peek.addEventListener('touchstart', event => { peekY = event.touches[0].clientY; }, {passive: true});
            peek.addEventListener('touchmove', event => {
                if (peekY !== null && peekY - event.touches[0].clientY > 24) { peekY = null; popup.open(); }
            }, {passive: true});
            peek.addEventListener('touchend', () => { peekY = null; });
        }
        return popup;
    }

    backdrop.onclick = () => current?.close();
    document.addEventListener('keydown', event => { if (event.key === 'Escape') current?.close(); });
    // 안드로이드 뒤로 가기(MainActivity): 열린 팝업이 있으면 그것만 닫습니다.
    window.closePopup = () => current ? current.close() : false;
    return {create, get openPopup() { return current; }};
})();
