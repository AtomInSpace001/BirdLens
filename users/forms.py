from allauth.account.forms import LoginForm


class BirdLensLoginForm(LoginForm):
    """allauth's sign-in form, with its checkbox in plain words."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "remember" in self.fields:
            self.fields["remember"].label = "Keep me signed in"
