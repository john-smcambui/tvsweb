sub init()
    m.top.functionName = "baixar"
end sub

' cada imagem vira cachefs:/mw_<sha256>.<ext> (o nome é o hash: arquivo baixado nunca muda)
sub baixar()
    req = m.top.request
    fs = CreateObject("roFileSystem")
    locais = {}
    falhas = []
    for each item in req.itens
        if item.tipo = "imagem"
            destino = "cachefs:/mw_" + item.sha256 + "." + item.ext
            if fs.Exists(destino)
                locais[item.sha256] = destino
            else
                xfer = CreateObject("roUrlTransfer")
                xfer.SetUrl(item.url)
                if LCase(Left(item.url, 6)) = "https:"
                    xfer.SetCertificatesFile("common:/certs/ca-bundle.crt")
                    xfer.InitClientCertificates()
                end if
                code = xfer.GetToFile(destino)
                if code = 200
                    locais[item.sha256] = destino
                    print "[tvsweb] mediaweb: baixada "; item.sha256
                else
                    fs.Delete(destino)
                    falhas.Push(item.id)
                    print "[tvsweb] mediaweb: falha ao baixar item "; item.id; " (http "; code; ")"
                end if
            end if
        end if
    end for
    m.top.response = { gen: req.gen, locais: locais, falhas: falhas }
end sub
