"""Tests for RFC 9457 response formatting and middleware."""

from django.http import HttpRequest, HttpResponse
from django.test import SimpleTestCase
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from api.responses import ProblemDetailsMiddleware, exception_handler, field_errors, problem_details


class ProblemDetailsTests(SimpleTestCase):
    """Verify problem response formatting and middleware behavior."""

    def test_field_errors_flattens_nested_values(self):
        """Flatten nested serializer messages into field paths."""
        self.assertEqual(
            field_errors({"items": [{"name": ["Required", "Invalid"]}]}),
            [
                {"field": "items.0.name", "message": "Required"},
                {"field": "items.0.name", "message": "Invalid"},
            ],
        )

    def test_problem_details_preserves_existing_problem(self):
        """Return an already normalized problem response unchanged."""
        data = {"type": "about:blank", "status": 418, "detail": "Already formatted"}
        self.assertIs(problem_details(data, 418), data)

    def test_problem_details_formats_extra_fields_and_missing_detail(self):
        """Convert extension fields and missing details into field errors."""
        self.assertEqual(
            problem_details({"detail": "Bad request", "field": "name"}, 400)["errors"],
            [{"field": "field", "message": "name"}],
        )
        self.assertEqual(
            problem_details({"name": ["Required"]}, 400)["errors"],
            [{"field": "name", "message": "Required"}],
        )

    def test_exception_handler_maps_framework_and_unknown_errors(self):
        """Preserve framework status and hide unexpected exception details."""
        validation = exception_handler(ValidationError({"name": "Required"}), {})
        self.assertEqual(validation.status_code, 400)
        self.assertEqual(str(validation.data["name"]), "Required")

        unknown = exception_handler(RuntimeError("secret"), {})
        self.assertEqual(unknown.status_code, 500)
        self.assertEqual(unknown.data, {"detail": "An unexpected error occurred."})

    def test_middleware_normalizes_api_errors_and_updates_content_length(self):
        """Format routing errors for API paths and recalculate content length."""
        response = HttpResponse("old", status=404)
        response["Content-Length"] = "3"
        middleware = ProblemDetailsMiddleware(lambda request: response)
        request = HttpRequest()
        request.path = "/api/missing"

        result = middleware(request)

        self.assertEqual(result["Content-Type"], "application/problem+json")
        self.assertEqual(int(result["Content-Length"]), len(result.content))
        self.assertIn(b'"code": "not_found"', result.content)

    def test_middleware_leaves_non_api_error_alone(self):
        """Leave routing errors outside API paths unchanged."""
        response = HttpResponse("missing", status=404)
        request = HttpRequest()
        request.path = "/missing"
        self.assertIs(ProblemDetailsMiddleware(lambda _: response)(request), response)

    def test_template_response_normalizes_drf_error(self):
        """Format DRF template responses as problem details."""
        response = Response({"detail": "No"}, status=403)
        result = ProblemDetailsMiddleware(lambda _: response).process_template_response(HttpRequest(), response)
        self.assertEqual(result.data["code"], "permission_denied")
        self.assertEqual(result.content_type, "application/problem+json")
