# Methods the web page calls through window.GreeniApp
-keepclassmembers class com.greeni.app.MainActivity$Bridge {
    @android.webkit.JavascriptInterface <methods>;
}
