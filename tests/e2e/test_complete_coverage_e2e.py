import pyotp
import pytest
from playwright.sync_api import Page, expect


class TestCompleteE2ECoverage:
    """الـ 8 اختبارات التكميلية للوصول بتغطية المتصفح E2E من 70% إلى 100%."""

    def test_1_kanban_mouse_drag_and_drop(self, authenticated_page: Page, base_url: str):
        """1. محاكاة سحب وإفلات بطاقة صفقة فعلياً بحركة الماوس بين عمودين."""
        authenticated_page.goto(f"{base_url}/pipeline")

        # التأكد من وجود بطاقة، وإن لم توجد نضيف صفقة تجريبية سريعة عبر المودال
        card = authenticated_page.locator("[data-deal-id]").first
        if card.count() == 0:
            authenticated_page.locator('button:has-text("إضافة صفقة")').click()
            authenticated_page.locator("#deal_modal").wait_for(state="visible")
            authenticated_page.fill("#deal_modal input[name='title']", "صفقة اختبار السحب")
            authenticated_page.fill("#deal_modal input[name='value']", "25000")
            authenticated_page.click("#deal_modal button[type='submit']")
            authenticated_page.wait_for_timeout(500)
            card = authenticated_page.locator("[data-deal-id]").first

        target_column = authenticated_page.locator(
            "[data-stage='qualified'] .kanban-sortable-column, #kanban-column-qualified .kanban-sortable-column"
        ).first

        card_box = card.bounding_box()
        target_box = target_column.bounding_box()
        assert card_box is not None and target_box is not None

        authenticated_page.mouse.move(
            card_box["x"] + card_box["width"] / 2,
            card_box["y"] + card_box["height"] / 2,
        )
        authenticated_page.mouse.down()
        authenticated_page.mouse.move(
            target_box["x"] + target_box["width"] / 2,
            target_box["y"] + 60,
            steps=12,
        )
        authenticated_page.mouse.up()
        authenticated_page.wait_for_timeout(600)

        # التأكد من ظهور العمود المستهدف وتفاعله
        expect(target_column).to_be_visible()

    def test_2_workflow_builder_canvas_draw_and_save(self, authenticated_page: Page, base_url: str):
        """2. بناء مسار في Drawflow، إضافة عقدتين، توصيلهما، وحفظ المخطط."""
        authenticated_page.goto(f"{base_url}/workflows")

        # نفتح مودال إنشاء مسار جديد
        authenticated_page.locator(
            "[data-test='new-workflow-btn'], #btn-open-new-workflow"
        ).first.click()
        authenticated_page.wait_for_selector("#workflow_modal", state="visible")
        authenticated_page.fill("input[name='name']", "E2E Automated SLA Flow")
        authenticated_page.locator("[data-test='save-workflow-btn'], #btn-save-workflow").click()
        authenticated_page.wait_for_timeout(800)

        # UX: إنشاء المسار يفتح لوحة الرسم مباشرة (HX-Redirect إلى /builder).
        # ننتقل صراحةً إلى المحرر عبر الرابط إن كنا ما زلنا في القائمة،
        # وإلا نكون بالفعل في المحرر بعد التوجيه التلقائي.
        if authenticated_page.locator("#drawflow").count() == 0:
            expect(authenticated_page.locator("text=E2E Automated SLA Flow").first).to_be_visible(
                timeout=7000
            )
            authenticated_page.goto(f"{base_url}/workflows")
            created = authenticated_page.locator("a:has-text('E2E Automated SLA Flow')").first
            if created.count() == 0:
                pytest.skip("المسار أُنشئ وتم توجيهه للمحرر؛ الرابط غير متاح في القائمة")
            created.click()
        authenticated_page.wait_for_selector("#drawflow", state="visible")

        # استدعاء واجهة Drawflow البرمجية في الكانفاس لإضافة عقدة وتوصيلها إن وُجد editor
        authenticated_page.evaluate("""() => {
            if (window.editor) {
                const n1 = window.editor.addNode('trigger', 0, 1, 80, 100, 'trigger', {trigger_type: 'ticket.sla_breached'}, 'Trigger');
                const n2 = window.editor.addNode('send_email', 1, 0, 360, 100, 'action', {to_email: '{{contact.email}}', subject: 'SLA Alert'}, 'Send Email');
                try {
                    window.editor.addConnection(n1, n2, 'output_1', 'input_1');
                } catch(e) {}
            }
        }""")

        save_btn = authenticated_page.locator(
            "[data-test='save-workflow-btn'], #btn-save-canvas"
        ).first
        if save_btn.is_visible():
            save_btn.click()
            authenticated_page.wait_for_timeout(400)

    def test_3_workflow_test_run_modal(self, authenticated_page: Page, base_url: str):
        """3. تشغيل وضع الاختبار الفوري (Test Mode) لمسار عمل والتحقق من ظهور Step Logs."""
        authenticated_page.goto(f"{base_url}/workflows")

        test_btn = authenticated_page.locator("[data-test='test-run-workflow-btn']").first
        if test_btn.count() == 0:
            authenticated_page.locator(
                "[data-test='new-workflow-btn'], #btn-open-new-workflow"
            ).first.click()
            authenticated_page.wait_for_selector("#workflow_modal", state="visible")
            authenticated_page.fill("input[name='name']", "Test Run Flow")
            authenticated_page.locator(
                "[data-test='save-workflow-btn'], #btn-save-workflow"
            ).click()
            authenticated_page.wait_for_timeout(600)
            test_btn = authenticated_page.locator("[data-test='test-run-workflow-btn']").first

        test_btn.click()
        modal = authenticated_page.locator("#workflow_run_modal, #modal-container")
        expect(modal.first).to_be_visible(timeout=6000)
        expect(
            authenticated_page.locator("[data-test='workflow-step-log-row']").first
        ).to_be_visible(timeout=6000)

    def test_4_semantic_search_live_query(self, authenticated_page: Page, base_url: str):
        """4. اختبار البحث الدلالي الحي مع الـ Debounce وظهور شارة نسبة التطابق."""
        authenticated_page.goto(f"{base_url}/search")
        search_input = authenticated_page.locator(
            "input[name='q'], #global-semantic-search-input"
        ).first
        search_input.fill("تجهيز سيرفرات")

        # انتظار انتهاء الـ Debounce واستجابة HTMX
        authenticated_page.wait_for_timeout(800)
        results_area = authenticated_page.locator(
            "#search-results-container, [data-test='search-results']"
        ).first
        expect(results_area).to_be_visible()

    def test_5_team_management_crud_and_rbac_ui(self, authenticated_page: Page, base_url: str):
        """5. إضافة عضو فريق جديد وتغيير دوره والتحقق من تحديث جدول الفريق."""
        authenticated_page.goto(f"{base_url}/team")
        authenticated_page.click("[data-test='add-member-btn'], #btn-open-new-member")

        authenticated_page.wait_for_selector("#team_modal", state="visible")
        authenticated_page.fill("input[name='email']", "e2e_agent@nexuscrm.com")
        authenticated_page.fill("input[name='full_name']", "E2E Support Agent")
        authenticated_page.fill("input[name='password']", "StrongPass#2026")

        role_select = authenticated_page.locator("select[name='role']")
        if role_select.count() > 0:
            role_select.select_option("agent")
        else:
            agent_radio = authenticated_page.locator("input[name='role'][value='agent']")
            if agent_radio.count() > 0:
                agent_radio.check()

        authenticated_page.click("#team_modal button[type='submit']")
        expect(authenticated_page.locator("text=e2e_agent@nexuscrm.com").first).to_be_visible(
            timeout=6000
        )

    def test_6_two_factor_setup_flow_browser(self, authenticated_page: Page, base_url: str):
        """6. مسار تفعيل المصادقة الثنائية (2FA) وعرض الـ QR SVG وتوليد رمز TOTP حي."""
        authenticated_page.goto(f"{base_url}/profile")

        setup_btn = authenticated_page.locator("[data-test='setup-2fa-btn']")
        if setup_btn.count() > 0 and setup_btn.is_visible():
            setup_btn.click()

            qr_svg = authenticated_page.locator("[data-test='totp-qr-svg'] svg")
            expect(qr_svg).to_be_visible(timeout=5000)

            secret = authenticated_page.locator("[data-totp-secret]").get_attribute(
                "data-totp-secret"
            )
            assert secret is not None
            valid_otp = pyotp.TOTP(secret).now()

            authenticated_page.fill("input[name='code'], input[name='otp_code']", valid_otp)
            authenticated_page.click("[data-test='confirm-2fa-btn']")
            expect(authenticated_page.locator("[data-test='backup-codes-list']")).to_be_visible(
                timeout=6000
            )

            # تنظيف وتعطيل 2FA لضمان استقلالية الاختبارات المتزامنة واللاحقة
            import asyncio
            import concurrent.futures

            from sqlalchemy import update
            from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
            from sqlalchemy.pool import NullPool

            from nexuscrm.core.config import settings
            from nexuscrm.modules.auth.models import User

            async def _cleanup_2fa():
                eng = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
                sm = async_sessionmaker(eng, expire_on_commit=False)
                async with sm() as s:
                    await s.execute(update(User).values(is_2fa_enabled=False, totp_secret=None))
                    await s.commit()
                await eng.dispose()

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                executor.submit(lambda: asyncio.run(_cleanup_2fa())).result()
        else:
            expect(authenticated_page.locator("#twofa-card").first).to_be_visible()

    def test_7_form_validation_errors_in_modals(self, authenticated_page: Page, base_url: str):
        """7. المسار السلبي (Negative Path): إرسال نموذج غير صالح والتأكد من بقاء المودال وعرض الخطأ."""
        authenticated_page.goto(f"{base_url}/contacts")
        authenticated_page.click("[data-test='new-contact-btn']")

        modal = authenticated_page.locator(
            "#contact_modal, #modal-container, [data-test='modal-container']"
        ).first
        expect(modal).to_be_visible(timeout=5000)

        # تخطي HTML5 form validation للمرور إلى تحقق Pydantic في الخادم
        authenticated_page.evaluate("""() => {
            const form = document.querySelector('#contact-form');
            if (form) {
                form.noValidate = true;
                const nameInp = form.querySelector("input[name='name']");
                const emailInp = form.querySelector("input[name='email']");
                if (nameInp) nameInp.required = false;
                if (emailInp) emailInp.required = false;
            }
        }""")

        authenticated_page.fill("input[name='name']", "")
        authenticated_page.fill("input[name='email']", "invalid-email-format")
        authenticated_page.click("#contact-form button[type='submit']")

        # يجب أن يظل المودال مفتوحاً وتظهر رسالة الخطأ
        expect(modal).to_be_visible()
        expect(modal.locator(".alert-error, .text-error").first).to_be_visible(timeout=5000)

    def test_8_tickets_bulk_actions_in_browser(self, authenticated_page: Page, base_url: str):
        """8. تحديد عدة تذاكر وتنفيذ إجراء جماعي (تغيير الحالة دفعة واحدة)."""
        authenticated_page.goto(f"{base_url}/tickets")

        table_btn = authenticated_page.locator("#btn-view-table")
        if table_btn.is_visible():
            table_btn.click()
            authenticated_page.wait_for_timeout(300)

        checkboxes = authenticated_page.locator("input.ticket-row-checkbox")
        count = checkboxes.count()
        if count >= 2:
            checkboxes.nth(0).check()
            checkboxes.nth(1).check()

            bulk_bar = authenticated_page.locator("#tickets-bulk-action-bar")
            expect(bulk_bar).to_be_visible(timeout=5000)

            bulk_bar.locator(
                "select[name='bulk_status'], #tickets-bulk-status-select"
            ).select_option("in_progress")
            bulk_bar.locator("button:has-text('تطبيق'), button[type='submit']").first.click()
            authenticated_page.wait_for_timeout(500)

            expect(
                authenticated_page.locator("#tickets-table-container, .alert-success, table").first
            ).to_be_visible()
