// Core EGL 1.5 pass-throughs for clients resolving functions through libEGL.
FORWARD(EGLBoolean, eglCopyBuffers,
        (EGLDisplay dpy, EGLSurface surface, EGLNativePixmapType target), (dpy, surface, target))
FORWARD(EGLContext, eglCreateContext,
        (EGLDisplay dpy, EGLConfig config, EGLContext share_context, const EGLint *attrib_list),
        (dpy, config, share_context, attrib_list))
FORWARD(EGLSurface, eglCreatePbufferSurface,
        (EGLDisplay dpy, EGLConfig config, const EGLint *attrib_list), (dpy, config, attrib_list))
FORWARD(EGLSurface, eglCreatePixmapSurface,
        (EGLDisplay dpy, EGLConfig config, EGLNativePixmapType pixmap, const EGLint *attrib_list),
        (dpy, config, pixmap, attrib_list))
FORWARD(EGLSurface, eglCreateWindowSurface,
        (EGLDisplay dpy, EGLConfig config, EGLNativeWindowType win, const EGLint *attrib_list),
        (dpy, config, win, attrib_list))
FORWARD(EGLBoolean, eglDestroyContext, (EGLDisplay dpy, EGLContext ctx), (dpy, ctx))
FORWARD(EGLBoolean, eglDestroySurface, (EGLDisplay dpy, EGLSurface surface), (dpy, surface))
FORWARD(EGLBoolean, eglGetConfigAttrib,
        (EGLDisplay dpy, EGLConfig config, EGLint attribute, EGLint *value),
        (dpy, config, attribute, value))
FORWARD(EGLDisplay, eglGetCurrentDisplay, (void), ())
FORWARD(EGLSurface, eglGetCurrentSurface, (EGLint readdraw), (readdraw))
FORWARD(EGLDisplay, eglGetDisplay, (EGLNativeDisplayType display_id), (display_id))
FORWARD(EGLint, eglGetError, (void), ())
FORWARD(EGLBoolean, eglInitialize, (EGLDisplay dpy, EGLint *major, EGLint *minor),
        (dpy, major, minor))
FORWARD(EGLBoolean, eglMakeCurrent,
        (EGLDisplay dpy, EGLSurface draw, EGLSurface read, EGLContext ctx), (dpy, draw, read, ctx))
FORWARD(EGLBoolean, eglQueryContext,
        (EGLDisplay dpy, EGLContext ctx, EGLint attribute, EGLint *value),
        (dpy, ctx, attribute, value))
FORWARD(const char *, eglQueryString, (EGLDisplay dpy, EGLint name), (dpy, name))
FORWARD(EGLBoolean, eglQuerySurface,
        (EGLDisplay dpy, EGLSurface surface, EGLint attribute, EGLint *value),
        (dpy, surface, attribute, value))
FORWARD(EGLBoolean, eglTerminate, (EGLDisplay dpy), (dpy))
FORWARD(EGLBoolean, eglWaitGL, (void), ())
FORWARD(EGLBoolean, eglWaitNative, (EGLint engine), (engine))
FORWARD(EGLBoolean, eglBindTexImage, (EGLDisplay dpy, EGLSurface surface, EGLint buffer),
        (dpy, surface, buffer))
FORWARD(EGLBoolean, eglReleaseTexImage, (EGLDisplay dpy, EGLSurface surface, EGLint buffer),
        (dpy, surface, buffer))
FORWARD(EGLBoolean, eglSurfaceAttrib,
        (EGLDisplay dpy, EGLSurface surface, EGLint attribute, EGLint value),
        (dpy, surface, attribute, value))
FORWARD(EGLBoolean, eglSwapInterval, (EGLDisplay dpy, EGLint interval), (dpy, interval))
FORWARD(EGLBoolean, eglBindAPI, (EGLenum api), (api))
FORWARD(EGLenum, eglQueryAPI, (void), ())
FORWARD(EGLSurface, eglCreatePbufferFromClientBuffer,
        (EGLDisplay dpy, EGLenum buftype, EGLClientBuffer buffer, EGLConfig config,
         const EGLint *attrib_list),
        (dpy, buftype, buffer, config, attrib_list))
FORWARD(EGLBoolean, eglReleaseThread, (void), ())
FORWARD(EGLBoolean, eglWaitClient, (void), ())
FORWARD(EGLContext, eglGetCurrentContext, (void), ())
FORWARD(EGLSync, eglCreateSync, (EGLDisplay dpy, EGLenum type, const EGLAttrib *attrib_list),
        (dpy, type, attrib_list))
FORWARD(EGLBoolean, eglDestroySync, (EGLDisplay dpy, EGLSync sync), (dpy, sync))
FORWARD(EGLint, eglClientWaitSync, (EGLDisplay dpy, EGLSync sync, EGLint flags, EGLTime timeout),
        (dpy, sync, flags, timeout))
FORWARD(EGLBoolean, eglGetSyncAttrib,
        (EGLDisplay dpy, EGLSync sync, EGLint attribute, EGLAttrib *value),
        (dpy, sync, attribute, value))
FORWARD(EGLImage, eglCreateImage,
        (EGLDisplay dpy, EGLContext ctx, EGLenum target, EGLClientBuffer buffer,
         const EGLAttrib *attrib_list),
        (dpy, ctx, target, buffer, attrib_list))
FORWARD(EGLBoolean, eglDestroyImage, (EGLDisplay dpy, EGLImage image), (dpy, image))
FORWARD(EGLDisplay, eglGetPlatformDisplay,
        (EGLenum platform, void *native_display, const EGLAttrib *attrib_list),
        (platform, native_display, attrib_list))
FORWARD(EGLSurface, eglCreatePlatformWindowSurface,
        (EGLDisplay dpy, EGLConfig config, void *native_window, const EGLAttrib *attrib_list),
        (dpy, config, native_window, attrib_list))
FORWARD(EGLSurface, eglCreatePlatformPixmapSurface,
        (EGLDisplay dpy, EGLConfig config, void *native_pixmap, const EGLAttrib *attrib_list),
        (dpy, config, native_pixmap, attrib_list))
FORWARD(EGLBoolean, eglWaitSync, (EGLDisplay dpy, EGLSync sync, EGLint flags), (dpy, sync, flags))
