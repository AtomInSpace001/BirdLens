from django.http import JsonResponse
from django.views.decorators.http import require_GET

from .services.geocoder import geocode_address


@require_GET
def geocode_view(request):
    query = request.GET.get("q", "").strip()

    if not query:
        return JsonResponse({"error": "Missing query parameter 'q'"}, status=400)

    results = geocode_address(query)

    if not results:
        return JsonResponse({"error": "No location found"}, status=404)

    return JsonResponse({"results": results})
