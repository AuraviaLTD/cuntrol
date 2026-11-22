# org.json comes from the platform.
-dontwarn org.json.**
# Tink references optional dependencies the connector does not use.
-dontwarn com.google.errorprone.annotations.**
-dontwarn javax.annotation.**
-dontwarn com.google.api.client.**
-dontwarn org.joda.time.**
-keep class org.unifiedpush.android.connector.** { *; }
