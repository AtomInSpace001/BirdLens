"""A trip becomes one or more shoots: each existing trip's place, radius and
days become its first shoot."""
import django.db.models.deletion
from django.db import migrations, models


def to_shoots(apps, schema_editor):
    Trip, Shoot = apps.get_model("users", "Trip"), apps.get_model("users", "Shoot")
    Shoot.objects.bulk_create(
        Shoot(trip=t, place_name=t.place_name, lat=t.lat, lon=t.lon, radius=t.radius, date=t.date, end_date=t.end_date)
        for t in Trip.objects.all())


def back_to_trips(apps, schema_editor):
    """Each trip gets its first shoot's place back; its other shoots are lost."""
    Trip = apps.get_model("users", "Trip")
    for trip in Trip.objects.all():
        first = trip.shoots.order_by("date", "created_at").first()
        if first is None:
            trip.delete()
            continue
        trip.place_name, trip.lat, trip.lon, trip.radius = first.place_name, first.lat, first.lon, first.radius
        trip.save()


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0002_trip_end_date'),
    ]

    operations = [
        migrations.CreateModel(
            name='Shoot',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('place_name', models.CharField(max_length=300)),
                ('lat', models.FloatField()),
                ('lon', models.FloatField()),
                ('radius', models.PositiveSmallIntegerField()),
                ('date', models.DateField()),
                ('end_date', models.DateField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('trip', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='shoots', to='users.trip')),
            ],
            options={
                'ordering': ['date', 'created_at'],
                'constraints': [models.UniqueConstraint(fields=('trip', 'lat', 'lon', 'radius', 'date'), name='users_shoot_one_per_search')],
            },
        ),
        # Optional for a moment, so going back can fill them in before they're required again
        migrations.AlterField(model_name='trip', name='lat', field=models.FloatField(null=True)),
        migrations.AlterField(model_name='trip', name='lon', field=models.FloatField(null=True)),
        migrations.AlterField(model_name='trip', name='radius', field=models.PositiveSmallIntegerField(null=True)),
        migrations.RunPython(to_shoots, back_to_trips),
        migrations.RemoveConstraint(model_name='trip', name='users_trip_one_per_search'),
        migrations.RemoveField(model_name='trip', name='lat'),
        migrations.RemoveField(model_name='trip', name='lon'),
        migrations.RemoveField(model_name='trip', name='radius'),
    ]
