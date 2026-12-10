local StandardCharsets = luajava.bindClass("java.nio.charset.StandardCharsets")
local Class = luajava.bindClass("java.lang.Class")
local JCasUtil = luajava.bindClass("org.apache.uima.fit.util.JCasUtil")
local Video = Class:forName("org.texttechnologylab.annotation.type.Video")

-- Read a parameter from either a Lua table or a LuaJ-wrapped Java Map.
local function param_get(params, key)
    if params == nil then return nil end
    local value = params[key]
    if value ~= nil then return tostring(value) end
    local ok, result = pcall(function() return params:get(key) end)
    if ok and result ~= nil then return tostring(result) end
    return nil
end

local OPTION_KEYS = {
    -- Speaker anonymization
    "language",
    -- Face anonymization (forwarded to duui-face_anon)
    "anon_type", "anon_degree", "redact_type", "face_type", "blur", "pixel",
    "diffusion_model", "clip_model", "seed", "guidance", "inference_steps",
    "vis_input", "height", "width", "hf_token", "sampling_mode",
    "frame_interval", "segment_duration", "representative_frames",
    "model_ttl_seconds", "model_cache_size",
}

local function copy_options(params, inputCas)
    local options = {}
    for _, key in ipairs(OPTION_KEYS) do
        local value = param_get(params, key)
        if value ~= nil then
            options[key] = value
        end
    end
    if options["language"] == nil then
        local lang = inputCas:getDocumentLanguage()
        if lang ~= nil and lang ~= "" and lang ~= "x-unspecified" then
            options["language"] = lang
        end
    end
    return options
end

function serialize(inputCas, outputStream, parameters)
    local videos = JCasUtil:select(inputCas, Video):iterator()
    if not videos:hasNext() then
        error("No Video annotation in source view")
    end
    local video = videos:next()
    if videos:hasNext() then
        error("Expected exactly one Video annotation per CAS")
    end

    local src = video:getSrc()
    if src == nil or not tostring(src):find("%S") then
        error("Video.src must contain non-empty Base64-encoded video data")
    end

    outputStream:write(json.encode({
        video = {
            src = src,
            length = video:getLength(),
            fps = video:getFps(),
            mimetype = video:getMimetype(),
            begin = video:getBegin(),
            ["end"] = video:getEnd(),
        },
        options = copy_options(parameters, inputCas),
    }))
end

function deserialize(inputCas, inputStream)
    local body = luajava.newInstance(
        "java.lang.String", inputStream:readAllBytes(), StandardCharsets.UTF_8
    )
    local result = json.decode(body)
    local data = result["video"]
    if data == nil then
        error("Video response is missing")
    end

    local video = luajava.newInstance("org.texttechnologylab.annotation.type.Video", inputCas)
    video:setSrc(data["src"])
    video:setLength(data["length"])
    video:setFps(data["fps"])
    video:setMimetype(data["mimetype"] or "video/mp4")
    video:setBegin(data["begin"])
    video:setEnd(data["end"])
    video:addToIndexes()
end
