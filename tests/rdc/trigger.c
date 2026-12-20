// Trigger separate single-frame captures before the fixture creates its
// only Vulkan instance. All argument and return values pass through unchanged.
#define _GNU_SOURCE
#ifndef RDC_FRAME_COUNT
#define RDC_FRAME_COUNT 6
#endif
#include <dlfcn.h>
#include <renderdoc_app.h>
#include <stdio.h>
#include <stdlib.h>
#include <vulkan/vulkan.h>

VKAPI_ATTR VkResult VKAPI_CALL vkCreateInstance(const VkInstanceCreateInfo *info,
                                                const VkAllocationCallbacks *alloc,
                                                VkInstance *instance) {
    PFN_vkCreateInstance next = (PFN_vkCreateInstance)dlsym(RTLD_NEXT, "vkCreateInstance");
    void *lib = dlopen("librenderdoc.so", RTLD_NOW | RTLD_NOLOAD);
    pRENDERDOC_GetAPI api = lib ? (pRENDERDOC_GetAPI)dlsym(lib, "RENDERDOC_GetAPI") : NULL;
    RENDERDOC_API_1_1_2 *rd = NULL;
    if (!next || !api || !api(eRENDERDOC_API_Version_1_1_2, (void **)&rd)) {
        fputs("RenderDoc capture API unavailable\n", stderr);
        exit(1);
    }
    rd->TriggerMultiFrameCapture(RDC_FRAME_COUNT);
    return next(info, alloc, instance);
}
