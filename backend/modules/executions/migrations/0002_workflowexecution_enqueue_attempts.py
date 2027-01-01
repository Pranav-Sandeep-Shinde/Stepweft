from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("executions", "0001_workflow_execution"),
    ]

    operations = [
        migrations.AddField(
            model_name="workflowexecution",
            name="enqueue_attempts",
            field=models.PositiveSmallIntegerField(default=0),
        ),
    ]
