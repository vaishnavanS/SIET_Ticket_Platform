from django.db.models.signals import post_save
from django.dispatch import receiver
from django.contrib.auth.models import User
from .models import UserProfile


@receiver(post_save, sender=User)
def create_user_profile(sender, instance, created, raw=False, **kwargs):
    """Create a UserProfile once when a User is created (skipped during loaddata fixtures)."""
    if created and not raw:
        UserProfile.objects.get_or_create(user=instance)
