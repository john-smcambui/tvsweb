sub init()
    m.top.functionName = "doRequest"
end sub

' request: { tag, gen, method ("GET"|"POST"), url, body (assocarray ou invalid), token }
sub doRequest()
    req = m.top.request
    result = { tag: req.tag, gen: req.gen, code: -1, body: invalid, error: "" }

    port = CreateObject("roMessagePort")
    xfer = CreateObject("roUrlTransfer")
    xfer.SetMessagePort(port)
    xfer.SetUrl(req.url)
    xfer.RetainBodyOnError(true)
    xfer.AddHeader("Accept", "application/json")
    xfer.AddHeader("Content-Type", "application/json")
    if req.token <> invalid and req.token <> ""
        xfer.AddHeader("X-TV-Token", req.token)
    end if
    if LCase(Left(req.url, 6)) = "https:"
        xfer.SetCertificatesFile("common:/certs/ca-bundle.crt")
        xfer.InitClientCertificates()
    end if

    if req.method = "POST"
        payload = "{}"
        if req.body <> invalid then payload = FormatJson(req.body)
        started = xfer.AsyncPostFromString(payload)
    else
        started = xfer.AsyncGetToString()
    end if

    if not started
        result.error = "não foi possível iniciar a requisição"
    else
        msg = wait(HttpTimeoutMs(), port)
        if type(msg) = "roUrlEvent"
            result.code = msg.GetResponseCode()
            text = msg.GetString()
            if text <> invalid and text <> "" then result.body = ParseJson(text)
            if result.code < 0 then result.error = msg.GetFailureReason()
        else
            xfer.AsyncCancel()
            result.error = "tempo esgotado"
        end if
    end if

    print "[tvsweb] http "; req.method; " "; req.url; " -> "; result.code; " "; result.error
    m.top.response = result
end sub
