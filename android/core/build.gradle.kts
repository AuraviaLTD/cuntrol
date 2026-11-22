plugins {
    id("org.jetbrains.kotlin.jvm")
}

kotlin { jvmToolchain(17) }

dependencies {
    // The app's HTTP transport lives here, so the JVM tests exercise the same code.
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    // Android ships org.json; the JVM build and tests need the same API.
    compileOnly("org.json:json:20250517")
    testImplementation("org.json:json:20250517")
    testImplementation(kotlin("test"))
    testImplementation("junit:junit:4.13.2")
}
