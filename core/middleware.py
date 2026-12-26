from django.shortcuts import redirect
from django.urls import resolve, Resolver404
class SubscriptionAccessMiddleware:
    ALLOWED={'appliance_release','home','login','register','logout','verify_code','resend_code','cancel_verification','subscription','subscription_select','subscription_free','subscription_enterprise','api_subscription_warning','api_voucher_login'}
    PREFIX_ALLOW=('/admin/','/static/','/api/','/p/')
    def __init__(self,get_response): self.get_response=get_response
    def __call__(self,request):
        if request.user.is_authenticated and not getattr(request,'tt_view_as',None) and hasattr(request.user,'business') and not any(request.path.startswith(p) for p in self.PREFIX_ALLOW):
            try: name=resolve(request.path_info).url_name
            except Resolver404: name=None
            # TapTap's own people on the platform (and in their account there): their own business being due is no reason
            # to throw them out of it
            if name and name.startswith('platform_'): return self.get_response(request)
            if name not in self.ALLOWED and not request.user.business.has_access:
                return redirect('subscription')
        return self.get_response(request)
