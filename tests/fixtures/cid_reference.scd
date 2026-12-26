<?xml version="1.0" encoding="UTF-8"?>
<!-- Hand-written, the SCD side of a CID comparison. REL_A is the relay being
     compared; REL_OTHER is only here so that a comparison reading the wrong
     IED's Private blocks would show. Every name and value is invented. Its
     counterpart, the relay's CID, is cid_device.cid.

     What differs between the two, one per kind:
       SEL_IedInfo             ClassFileVersion 010 -> 011; the CID also adds
                               CidSentTime and a different IcdFilePath, which
                               are export bookkeeping and must not show.
       SEL_IedComm             FtpUsername only on the relay (generic type).
       SEL_HostFile            only in the SCD (generic type).
       SEL_Quality_Processing  VB002 changes value, VB003 only on the relay.
       SEL_GooseSubscription   PUB_1 index 3 -> 5 and its 2nd entry changes;
                               PUB_2 identical; PUB_3 only here; PUB_4 only
                               on the relay.
       SEL_SVSubscription      MU_1 has no index here, index 2 on the relay,
                               and one entry changes.
       SEL_GOOSETXAddress      GoSB10's APPID 0010 -> 0011.
       SEL_GOOSETXMinTime      identical, so absent from the result.
       Siemens-IED-Id          not SEL's, so never compared.

     And the short addresses of the two supervision LNs, which are no
     Private: every one of PUB_1_5LGOS3's moves slot 3 -> 5, as PUB_1's index
     does, and every one of LSVS1's 1 -> 2, which MU_1's index cannot prove. -->
<SCL xmlns="http://www.iec.ch/61850/2003/SCL"
     xmlns:esel="http://www.selinc.com/2006/61850"
     version="2007" revision="B" release="4">
  <Header id="REFERENCE" version="1" revision="1.0" toolID="AcSELerator Architect"/>
  <IED name="REL_A" type="SEL_487E" manufacturer="SEL" configVersion="487E-3">
    <Private type="SEL_IedInfo">
      <esel:ModelNumber>SEL-487E</esel:ModelNumber>
      <esel:ModelNumber>SEL-487E-3</esel:ModelNumber>
      <esel:ModelVersionMin>R400</esel:ModelVersionMin>
      <esel:ClassFileVersion>010</esel:ClassFileVersion>
      <esel:IcdFilePath>C:\Palette\REL_A.ICD</esel:IcdFilePath>
    </Private>
    <Private type="SEL_IedComm">
      <esel:MMS inactivityTimeout="900" />
    </Private>
    <Private type="SEL_HostFile">
      <esel:host_file path="SETTINGS\" filename="SET_LCC.TXT" allowRemoval="false">[LCC]
		"PROTSEL1",""</esel:host_file>
    </Private>
    <Private type="SEL_Quality_Processing">
      <esel:QualityProcessing address="VB001" value="q=0x1807" />
      <esel:QualityProcessing address="VB002" value="q=0x1807" />
    </Private>
    <Private type="SEL_GooseSubscription">
      <esel:GooseSubscription iedName="PUB_1" ldInst="CFG" cbName="GoSB01" datSet="DS1" appId="PUB_1_GO1" goCbRef="PUB_1CFG/LLN0$GO$GoSB01" pubRxStatus="VB050" confRev="1" mAddr="01-0C-CD-01-00-01" APPID="0001" VLAN-ID="001" VLAN-PRIORITY="4" datSetRef="PUB_1CFG/LLN0$DS1" index="3">
        <esel:GooseRxEntry tdlString="{(VB001$r0)Bool,(r0$o0x1807)BVstring13,Utctime}" />
        <esel:GooseRxEntry tdlString="{Bool,BVstring13,Utctime}" />
      </esel:GooseSubscription>
      <esel:GooseSubscription iedName="PUB_2" ldInst="CFG" cbName="GoSB02" datSet="DS2" appId="PUB_2_GO2" goCbRef="PUB_2CFG/LLN0$GO$GoSB02" confRev="1" mAddr="01-0C-CD-01-00-02" APPID="0002" VLAN-ID="002" VLAN-PRIORITY="4" datSetRef="PUB_2CFG/LLN0$DS2" index="1">
        <esel:GooseRxEntry tdlString="{(VB010$r0)Bool,(r0$o0x1807)BVstring13,Utctime}" />
      </esel:GooseSubscription>
      <esel:GooseSubscription iedName="PUB_3" ldInst="CFG" cbName="GoSB03" datSet="DS3" goCbRef="PUB_3CFG/LLN0$GO$GoSB03" confRev="1" mAddr="01-0C-CD-01-00-03" APPID="0003" VLAN-ID="003" VLAN-PRIORITY="4" index="2">
        <esel:GooseRxEntry tdlString="{Bool,BVstring13,Utctime}" />
      </esel:GooseSubscription>
    </Private>
    <Private type="SEL_SVSubscription">
      <esel:SVSubscription smvID="MU_1_SV1" smpRate="4800" smpMod="SmpPerSec" nofASDU="1" svCbRef="MU_1CFG/LLN0$MS$SVPB01" confRev="1" mAddr="01-0C-CD-04-00-01" APPID="4001" VLAN-ID="401" VLAN-PRIORITY="4" datSetRef="MU_1CFG/LLN0$PhsMeas1">
        <esel:SVRxEntry tdlString="(IAS)Long" />
        <esel:SVRxEntry tdlString="BVstring13" />
      </esel:SVSubscription>
    </Private>
    <Private type="Siemens-IED-Id">REL_A</Private>
    <AccessPoint name="S1">
      <Server>
        <LDevice inst="CFG">
          <LN0 lnType="LN0" lnClass="LLN0" inst="">
            <GSEControl name="GoSB10" datSet="DS10" confRev="1" appID="REL_A_GO10">
              <Private type="SEL_GOOSETXAddress">
                <esel:Address>
                  <esel:P type="MAC-Address">01-0C-CD-01-00-10</esel:P>
                  <esel:P type="APPID">0010</esel:P>
                  <esel:P type="VLAN-ID">010</esel:P>
                  <esel:P type="VLAN-PRIORITY">4</esel:P>
                </esel:Address>
              </Private>
              <Private type="SEL_GOOSETXMinTime">
                <esel:MinTime>4</esel:MinTime>
              </Private>
            </GSEControl>
          </LN0>
          <LN prefix="PUB_1_5" lnClass="LGOS" inst="3" lnType="LGOS">
            <DOI name="NdsCom"><DAI name="stVal" sAddr="db:GNCM3" /></DOI>
            <DOI name="BufOvflCnt"><DAI name="stVal" sAddr="db:GBFO3" /></DOI>
            <DOI name="St"><DAI name="stVal" sAddr="db:GST3" /></DOI>
          </LN>
          <LN lnClass="LSVS" inst="1" lnType="LSVS">
            <DOI name="NdsCom"><DAI name="stVal" sAddr="db:SNCM1" /></DOI>
            <DOI name="St"><DAI name="stVal" sAddr="db:SST1" /></DOI>
          </LN>
        </LDevice>
      </Server>
    </AccessPoint>
  </IED>
  <IED name="REL_OTHER" type="SEL_487E" manufacturer="SEL">
    <Private type="SEL_IedComm">
      <esel:MMS inactivityTimeout="300" />
    </Private>
    <Private type="SEL_Quality_Processing">
      <esel:QualityProcessing address="VB099" value="q=0x0000" />
    </Private>
  </IED>
</SCL>
