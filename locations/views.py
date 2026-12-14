from django.http import JsonResponse
from django.views.decorators.http import require_GET

from core.limits import limited

from .services.geocoder import geocode_address
from .services.places import suggest


@require_GET
@limited
def geocode_view(request):
    query = request.GET.get("q", "").strip()[:200]

    if not query:
        return JsonResponse({"error": "Missing query parameter 'q'"}, status=400)

    results = geocode_address(query)

    if results is None:
        return JsonResponse({"error": "The place search can't be reached"}, status=503)
    if not results:
        return JsonResponse({"error": "No location found"}, status=404)

    return JsonResponse({"results": results})


@require_GET
def suggest_view(request):
    """Places for what's typed so far, from LeBird's own list."""
    return JsonResponse({"results": suggest(request.GET.get("q", "")[:100])})
