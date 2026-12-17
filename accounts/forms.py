from django import forms
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.db import transaction
from .models import UserRole, AccountType, UserProfile
from tickets.models import Category


ALLOWED_COLLEGE_EMAIL_DOMAINS = {
    'srishakthi.ac.in': AccountType.STUDENT,
    'siet.ac.in': AccountType.TEACHER,
}


def classify_college_email(email):
    """Return AccountType for allowed SIET domains, or None if domain is not permitted."""
    email = (email or '').strip().lower()
    if '@' not in email:
        return None
    domain = email.rsplit('@', 1)[1]
    return ALLOWED_COLLEGE_EMAIL_DOMAINS.get(domain)


class SelfRegistrationForm(forms.ModelForm):
    first_name = forms.CharField(max_length=150, required=True, label='First name')
    last_name = forms.CharField(max_length=150, required=True, label='Last name')
    email = forms.EmailField(required=True, label='College Email')
    department = forms.CharField(max_length=100, required=False, label='Department (Optional)')
    password = forms.CharField(widget=forms.PasswordInput, min_length=8, label='Password')
    password_confirmation = forms.CharField(widget=forms.PasswordInput, label='Confirm Password')

    class Meta:
        model = User
        fields = ('username', 'first_name', 'last_name', 'email', 'department', 'password', 'password_confirmation')

    def clean_username(self):
        username = (self.cleaned_data.get('username') or '').strip()
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError('This username is already taken. Please choose another.')
        return username

    def clean_email(self):
        email = (self.cleaned_data.get('email') or '').strip().lower()
        account_type = classify_college_email(email)
        if not account_type:
            raise forms.ValidationError(
                'Please use your official college email (@srishakthi.ac.in for Students or @siet.ac.in for Teachers).'
            )
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError('An account with this college email already exists.')
        return email

    def clean(self):
        cleaned_data = super().clean()
        pwd = cleaned_data.get('password')
        pwd_confirm = cleaned_data.get('password_confirmation')
        if pwd and pwd_confirm and pwd != pwd_confirm:
            self.add_error('password_confirmation', 'Passwords do not match.')
        elif pwd:
            temp_user = User(
                username=cleaned_data.get('username') or '',
                first_name=cleaned_data.get('first_name') or '',
                last_name=cleaned_data.get('last_name') or '',
                email=cleaned_data.get('email') or '',
            )
            try:
                validate_password(pwd, user=temp_user)
            except forms.ValidationError as exc:
                self.add_error('password', exc)
        return cleaned_data

    def save(self, commit=True):
        user = super().save(commit=False)
        email = self.cleaned_data['email'].strip().lower()
        user.email = email
        user.set_password(self.cleaned_data['password'])
        user.is_staff = False
        user.is_superuser = False
        account_type = classify_college_email(email) or AccountType.STUDENT
        if commit:
            with transaction.atomic():
                user.save()
                profile, _ = UserProfile.objects.get_or_create(user=user)
                profile.role = UserRole.NORMAL_USER
                profile.account_type = account_type
                profile.department = (self.cleaned_data.get('department') or '').strip()[:100]
                profile.is_active = True
                profile.is_suspended = False
                profile.is_email_verified = False
                profile.requires_email_verification = True
                profile.save()
        return user


class AdminUserCreationForm(forms.ModelForm):
    password = forms.CharField(widget=forms.PasswordInput, min_length=8)
    password_confirmation = forms.CharField(widget=forms.PasswordInput, label='Confirm password')
    role = forms.ChoiceField(choices=UserRole.choices)
    account_type = forms.ChoiceField(choices=AccountType.choices, initial=AccountType.STUDENT, required=False)

    class Meta:
        model = User
        fields = ('username', 'email', 'first_name', 'last_name', 'password', 'password_confirmation', 'role', 'account_type')

    def clean_username(self):
        username = (self.cleaned_data.get('username') or '').strip()
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError('A user with this username already exists.')
        return username

    def clean_email(self):
        email = (self.cleaned_data.get('email') or '').strip().lower()
        if email and User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError('An account with this email address already exists.')
        return email

    def clean(self):
        cleaned_data = super().clean()
        pwd = cleaned_data.get('password')
        if pwd != cleaned_data.get('password_confirmation'):
            raise forms.ValidationError('Passwords do not match.')
        if pwd:
            temp_user = User(
                username=cleaned_data.get('username') or '',
                email=cleaned_data.get('email') or '',
            )
            try:
                validate_password(pwd, user=temp_user)
            except forms.ValidationError as exc:
                self.add_error('password', exc)
        return cleaned_data

    def save(self, commit=True):
        user = super().save(commit=False)
        user.email = (self.cleaned_data.get('email') or '').strip().lower()
        user.set_password(self.cleaned_data['password'])
        user.is_staff = (self.cleaned_data['role'] == UserRole.ADMIN)
        user.is_superuser = False
        if commit:
            with transaction.atomic():
                user.save()
                profile, _ = UserProfile.objects.get_or_create(user=user)
                profile.role = self.cleaned_data['role']
                detected_type = classify_college_email(user.email)
                profile.account_type = self.cleaned_data.get('account_type') or detected_type or AccountType.STUDENT
                profile.is_active = True
                profile.is_suspended = False
                profile.requires_email_verification = False
                if user.email:
                    profile.is_email_verified = True
                profile.save()
        return user


class CategoryForm(forms.ModelForm):
    class Meta:
        model = Category
        fields = ('name', 'description')

    def clean_name(self):
        name = (self.cleaned_data.get('name') or '').strip()
        qs = Category.objects.filter(name__iexact=name)
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError('An Issue Title with this name already exists.')
        return name
