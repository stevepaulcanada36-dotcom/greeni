package com.greeni.app;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.res.ColorStateList;
import android.content.res.Configuration;
import android.graphics.Insets;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.print.PrintAttributes;
import android.print.PrintManager;
import android.provider.MediaStore;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;
import android.window.OnBackInvokedDispatcher;

import androidx.core.content.FileProvider;

import java.io.File;
import java.io.IOException;
import java.util.ArrayList;
import java.util.List;

/**
 * Greeni as an Android app: the site in a full-screen WebView. Pages on the Greeni host stay inside the app;
 * everything else (Maps, phone, UPI apps, WhatsApp, other websites) opens in the app made for it.
 */
public class MainActivity extends Activity {

    private static final int PICK_FILE = 1;
    private static final int ASK_LIVE = 2;       // camera permission for the live freshness check
    private static final int ASK_PHOTO = 3;      // camera permission for a photo upload
    private static final String BASE = BuildConfig.BASE_URL;

    private WebView web;
    private ProgressBar bar;
    private ValueCallback<Uri[]> pending;   // the page's file input waiting for a photo
    private WebChromeClient.FileChooserParams pendingParams;
    private PermissionRequest liveRequest;   // the freshness page waiting for the camera
    private View offline;                    // the "can't reach Greeni" screen
    private boolean failed;                  // the page now loading (or last loaded) did not arrive
    private final Runnable retry = () -> {
        if (failed) web.reload();
    };
    private Uri cameraUri;                   // where the camera app writes its photo

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);

        FrameLayout root = new FrameLayout(this);
        web = new WebView(this);
        root.addView(web, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        bar = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        bar.setMax(100);
        bar.setProgressTintList(ColorStateList.valueOf(Color.parseColor("#1D7A3E")));
        root.addView(bar, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(4)));
        offline = buildOffline();
        root.addView(offline, 1, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        setContentView(root);
        fitBars(root);
        // Android 16 no longer calls onBackPressed() for apps that target it; this is its replacement (Android 13+).
        if (Build.VERSION.SDK_INT >= 33) {
            getOnBackInvokedDispatcher().registerOnBackInvokedCallback(OnBackInvokedDispatcher.PRIORITY_DEFAULT, this::goBack);
        }

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(true);
        s.setMediaPlaybackRequiresUserGesture(true);
        s.setUserAgentString(s.getUserAgentString() + " GreeniApp/" + BuildConfig.VERSION_NAME);
        CookieManager.getInstance().setAcceptCookie(true);
        web.addJavascriptInterface(new Bridge(), "GreeniApp");

        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest req) {
                return openOutside(req.getUrl());
            }

            @Override
            public void onPageStarted(WebView view, String url, Bitmap favicon) {
                bar.setVisibility(View.VISIBLE);
                failed = false;
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                bar.setVisibility(View.GONE);
                if (!failed) offline.setVisibility(View.GONE);
                CookieManager.getInstance().flush();     // keep the sign-in if the app is closed
                // Share sheet and printing go through Android, which the WebView does not offer itself.
                view.evaluateJavascript(
                        "if(window.GreeniApp){navigator.share=function(d){d=d||{};GreeniApp.share(d.title||'',d.text||'',d.url||'');return Promise.resolve();};"
                        + "window.print=function(){GreeniApp.print(document.title||'Greeni');};}", null);
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest req, WebResourceError err) {
                if (req.isForMainFrame()) android.util.Log.w("Greeni", "load failed: " + err.getErrorCode() + " " + err.getDescription());
                if (req.isForMainFrame()) showOffline();
            }

            @Override
            public void onReceivedHttpError(WebView view, WebResourceRequest req, WebResourceResponse resp) {
                // The host's bare gateway error. (Its 503 "waking up" page reloads by itself, so that one stays.)
                int code = resp.getStatusCode();
                if (req.isForMainFrame() && (code == 502 || code == 504)) showOffline();
            }
        });

        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onProgressChanged(WebView view, int p) {
                bar.setProgress(p);
            }

            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
                if (pending != null) pending.onReceiveValue(null);
                pending = callback;
                if (hasCamera() && !cameraAllowed()) {
                    pendingParams = params;
                    requestPermissions(new String[]{Manifest.permission.CAMERA}, ASK_PHOTO);
                    return true;
                }
                return pickPhoto(params);
            }

            /** The live freshness check opens the camera inside the page. Only Greeni's own pages, only the camera. */
            @Override
            public void onPermissionRequest(PermissionRequest req) {
                boolean camera = false;
                for (String r : req.getResources()) if (PermissionRequest.RESOURCE_VIDEO_CAPTURE.equals(r)) camera = true;
                if (!camera || !hasCamera() || !isOurs(req.getOrigin())) {
                    req.deny();
                } else if (cameraAllowed()) {
                    req.grant(new String[]{PermissionRequest.RESOURCE_VIDEO_CAPTURE});
                } else {
                    if (liveRequest != null) liveRequest.deny();
                    liveRequest = req;
                    requestPermissions(new String[]{Manifest.permission.CAMERA}, ASK_LIVE);
                }
            }

            @Override
            public void onPermissionRequestCanceled(PermissionRequest req) {
                if (req == liveRequest) liveRequest = null;
            }
        });

        if (saved != null) web.restoreState(saved);
        else web.loadUrl(startUrl(getIntent()));
    }

    private String startUrl(Intent intent) {
        Uri data = intent != null ? intent.getData() : null;
        if (data != null && isOurs(data)) return data.toString();
        return BASE + "/";
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        Uri data = intent.getData();
        if (data != null && isOurs(data)) web.loadUrl(data.toString());
    }

    private boolean hasCamera() {
        return getPackageManager().hasSystemFeature(PackageManager.FEATURE_CAMERA_ANY);
    }

    private boolean cameraAllowed() {
        return checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED;
    }

    @Override
    public void onRequestPermissionsResult(int request, String[] names, int[] results) {
        super.onRequestPermissionsResult(request, names, results);
        if (request == ASK_LIVE && liveRequest != null) {
            if (cameraAllowed()) liveRequest.grant(new String[]{PermissionRequest.RESOURCE_VIDEO_CAPTURE});
            else liveRequest.deny();
            liveRequest = null;
        } else if (request == ASK_PHOTO && pending != null && pendingParams != null) {
            pickPhoto(pendingParams);        // without the camera, the gallery still works
            pendingParams = null;
        }
    }

    private boolean isOurs(Uri u) {
        Uri base = Uri.parse(BASE);
        return base.getScheme() != null && base.getScheme().equals(u.getScheme()) && base.getHost() != null
                && base.getHost().equalsIgnoreCase(u.getHost()) && base.getPort() == u.getPort();
    }

    /** True when the link was handed to another app; false keeps it in the WebView. */
    private boolean openOutside(Uri u) {
        String scheme = u.getScheme() == null ? "" : u.getScheme();
        if (isOurs(u)) return false;
        // Payment pages load inside the app so the checkout can finish and return to Greeni.
        String host = u.getHost() == null ? "" : u.getHost().toLowerCase(java.util.Locale.ROOT);
        if ("https".equals(scheme) && (host.equals("razorpay.com") || host.endsWith(".razorpay.com"))) return false;
        try {
            Intent i;
            if ("intent".equals(scheme)) {
                i = Intent.parseUri(u.toString(), Intent.URI_INTENT_SCHEME);
                i.addCategory(Intent.CATEGORY_BROWSABLE);
                i.setComponent(null);
                i.setSelector(null);
            } else {
                i = new Intent(Intent.ACTION_VIEW, u);
            }
            startActivity(i);
        } catch (ActivityNotFoundException | java.net.URISyntaxException e) {
            Toast.makeText(this, R.string.no_app, Toast.LENGTH_SHORT).show();
        }
        return true;
    }

    private boolean pickPhoto(WebChromeClient.FileChooserParams params) {
        Intent pick;
        try {
            pick = params.createIntent();
        } catch (Exception e) {
            pick = new Intent(Intent.ACTION_GET_CONTENT).setType("image/*").addCategory(Intent.CATEGORY_OPENABLE);
        }
        List<Intent> extra = new ArrayList<>();
        cameraUri = null;
        boolean images = false;
        for (String a : params.getAcceptTypes()) if (a == null || a.isEmpty() || a.startsWith("image")) images = true;
        // An app that lists the camera permission may only open the camera app once it is allowed.
        if (images && cameraAllowed()) {
            try {
                File dir = new File(getCacheDir(), "photos");
                if (!dir.exists() && !dir.mkdirs()) throw new IOException("no photo folder");
                File f = File.createTempFile("photo_", ".jpg", dir);
                cameraUri = FileProvider.getUriForFile(this, getPackageName() + ".files", f);
                Intent cam = new Intent(MediaStore.ACTION_IMAGE_CAPTURE).putExtra(MediaStore.EXTRA_OUTPUT, cameraUri)
                        .addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION | Intent.FLAG_GRANT_READ_URI_PERMISSION);
                if (cam.resolveActivity(getPackageManager()) != null) extra.add(cam);
                else cameraUri = null;
            } catch (IOException e) {
                cameraUri = null;
            }
        }
        Intent chooser;
        if (params.isCaptureEnabled() && !extra.isEmpty()) {
            chooser = extra.get(0);     // the page asked for the camera (rider and grower photos)
        } else {
            chooser = Intent.createChooser(pick, getString(R.string.choose_photo));
            chooser.putExtra(Intent.EXTRA_INITIAL_INTENTS, extra.toArray(new Intent[0]));
        }
        try {
            startActivityForResult(chooser, PICK_FILE);
            return true;
        } catch (ActivityNotFoundException e) {
            pending = null;
            Toast.makeText(this, R.string.no_app, Toast.LENGTH_SHORT).show();
            return false;
        }
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (request != PICK_FILE || pending == null) return;
        Uri[] got = null;
        if (result == RESULT_OK) {
            if (data != null && (data.getData() != null || data.getClipData() != null)) {
                got = WebChromeClient.FileChooserParams.parseResult(result, data);
            } else if (cameraUri != null) {
                got = new Uri[]{cameraUri};      // the camera app wrote straight to our file
            }
        }
        pending.onReceiveValue(got);
        pending = null;
    }

    /** Drawn over the page, not loaded as a page, so it never ends up in the back history. */
    private View buildOffline() {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setGravity(Gravity.CENTER);
        box.setPadding(dp(32), dp(32), dp(32), dp(32));
        box.setClickable(true);             // touches must not reach the page underneath
        TextView title = new TextView(this);
        title.setText(R.string.offline_title);
        title.setTextSize(22);
        title.setTypeface(null, Typeface.BOLD);
        title.setGravity(Gravity.CENTER);
        TextView text = new TextView(this);
        text.setText(R.string.offline_text);
        text.setTextSize(16);
        text.setGravity(Gravity.CENTER);
        text.setPadding(0, dp(12), 0, dp(20));
        Button again = new Button(this);
        again.setText(R.string.try_again);
        again.setAllCaps(false);
        again.setTextColor(Color.WHITE);
        again.setBackgroundTintList(ColorStateList.valueOf(Color.parseColor("#1D7A3E")));
        again.setOnClickListener(v -> retry.run());
        box.addView(title);
        box.addView(text);
        box.addView(again, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        box.setVisibility(View.GONE);
        return box;
    }

    private void showOffline() {
        failed = true;
        offline.setVisibility(View.VISIBLE);
        web.removeCallbacks(retry);
        web.postDelayed(retry, 6000);       // also try by itself, so the app recovers when the signal comes back
    }

    @Override
    public void onBackPressed() {      // Android 12 and older
        goBack();
    }

    /** Back one page, or leave the app from the first page. */
    private void goBack() {
        if (web.canGoBack()) web.goBack();
        else finish();
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        web.saveState(out);
    }

    @Override
    protected void onResume() {
        super.onResume();
        retry.run();
    }

    @Override
    protected void onPause() {
        super.onPause();
        web.removeCallbacks(retry);
        CookieManager.getInstance().flush();
    }

    @Override
    protected void onDestroy() {
        web.removeCallbacks(retry);
        web.destroy();
        super.onDestroy();
    }

    /** Keep the page clear of the status bar, navigation bar, notch and keyboard (Android 15+ draws edge to edge). */
    private void fitBars(View root) {
        boolean night = (getResources().getConfiguration().uiMode & Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES;
        int bg = Color.parseColor(night ? "#0B110D" : "#F7FAF6");
        root.setBackgroundColor(bg);
        offline.setBackgroundColor(bg);
        if (Build.VERSION.SDK_INT >= 30) {
            WindowInsetsController c = getWindow().getInsetsController();
            if (c != null) {
                int light = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
                c.setSystemBarsAppearance(night ? 0 : light, light);
            }
        } else if (Build.VERSION.SDK_INT >= 26 && !night) {
            root.setSystemUiVisibility(View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR);
        }
        root.setOnApplyWindowInsetsListener((v, in) -> {
            if (Build.VERSION.SDK_INT >= 30) {
                Insets i = in.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
                v.setPadding(i.left, i.top, i.right, i.bottom);
                return WindowInsets.CONSUMED;
            }
            v.setPadding(in.getSystemWindowInsetLeft(), in.getSystemWindowInsetTop(), in.getSystemWindowInsetRight(), in.getSystemWindowInsetBottom());
            return in.consumeSystemWindowInsets();
        });
    }

    private int dp(int v) {
        return Math.round(v * getResources().getDisplayMetrics().density);
    }

    /** Called from the page as window.GreeniApp. Only Greeni's own pages run in this WebView. */
    class Bridge {
        @JavascriptInterface
        public void share(String title, String text, String url) {
            String body = (text == null || text.isEmpty()) ? url : (text + " " + url).trim();
            Intent i = new Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, body);
            if (title != null && !title.isEmpty()) i.putExtra(Intent.EXTRA_SUBJECT, title);
            runOnUiThread(() -> startActivity(Intent.createChooser(i, getString(R.string.share))));
        }

        @JavascriptInterface
        public void print(String title) {
            runOnUiThread(() -> {
                PrintManager pm = (PrintManager) getSystemService(Context.PRINT_SERVICE);
                if (pm != null) pm.print(title, web.createPrintDocumentAdapter(title), new PrintAttributes.Builder().build());
            });
        }
    }
}
