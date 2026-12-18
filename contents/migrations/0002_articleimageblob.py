from django.db import migrations, models
import contents.storage


class Migration(migrations.Migration):
    dependencies = [("contents", "0001_initial")]
    operations = [
        migrations.CreateModel(
            name="ArticleImageBlob",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=100, unique=True)),
                ("data", models.BinaryField()),
            ],
        ),
        migrations.AlterField(
            model_name="contentitem",
            name="representative_image",
            field=models.ImageField(blank=True, storage=contents.storage.ArticleImageStorage(), upload_to="article_images/"),
        ),
    ]
